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


def test_login_placeholder_and_archive_badges_follow_theme(qtbot):
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QColor, QImage
    from PyQt6.QtWidgets import QVBoxLayout
    from krok_helper.bilibili_publish.account import _QrLabel, QrLoginTicket
    from krok_helper.bilibili_publish.models import ARCHIVE_KIND_REJECTED, ARCHIVE_KIND_REVIEWING
    from krok_helper.bilibili_publish.widgets import StatusBadge
    from krok_helper.theme_workbench import ThemeMode, palette, theme

    parent = QWidget()
    qtbot.addWidget(parent)
    layout = QVBoxLayout(parent)
    qr = _QrLabel(parent)
    layout.addWidget(qr)
    badge = StatusBadge(parent)
    layout.addWidget(badge)
    parent.show()
    image = QImage(16, 16, QImage.Format.Format_RGB32)
    image.fill(QColor("black"))
    data = QBuffer()
    data.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(data, "PNG")
    ticket = QrLoginTicket("https://example.org", "key", bytes(data.data()))
    original = theme.mode
    try:
        badge.set_badge("审核中", ARCHIVE_KIND_REVIEWING)
        for mode in (ThemeMode.LIGHT, ThemeMode.DARK):
            theme.mode = mode
            p = palette()
            qtbot.waitUntil(lambda: badge.palette().windowText().color() == QColor(p.warning_text))
            assert badge.palette().window().color() == QColor(p.warning_bg)
            assert qr.palette().window().color() == QColor(p.input_bg)
        qr.show_ticket(ticket)
        assert qr.palette().window().color() == QColor("white")
        badge.set_badge("未通过", ARCHIVE_KIND_REJECTED)
        assert badge.palette().windowText().color() == QColor(palette().error_text)
        qr.clear_ticket("已过期")
        assert qr.pixmap().isNull() and qr.palette().window().color() == QColor(palette().input_bg)
    finally:
        theme.mode = original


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


def test_watermark_starts_from_the_account_setting_until_chosen(page, tmp_path) -> None:
    widget, _calls = page
    metadata = _metadata()
    metadata.watermark = True
    widget._on_metadata_loaded(metadata)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\0")
    widget.add_videos([video])

    assert widget.watermark_switch.isChecked() and widget.watermark_switch.isEnabled()
    assert widget._build_plan().draft.watermark == 1

    widget.watermark_switch.setChecked(False)
    widget._on_metadata_loaded(metadata)  # reloading the account keeps the choice
    assert widget._build_plan().draft.watermark == 0

    widget._clear_form()
    assert widget.watermark_switch.isChecked()

    widget._set_copyright(COPYRIGHT_REPRINT)
    assert not widget.watermark_row.isVisibleTo(widget)
    assert widget._build_plan().draft.to_payload()["watermark"] == {"state": 0}


def test_edit_sets_the_watermark_only_for_new_videos(page, tmp_path) -> None:
    widget, _calls = page
    metadata = _metadata()
    metadata.watermark = True
    widget._on_metadata_loaded(metadata)
    draft = ArchiveDraft(title="旧", tid=24, tags=["a"], aid=1, cover="u",
                         videos=[VideoPart("n1", "P1", cid=1001)], watermark=0)

    widget._enter_edit_mode("BV1xx", draft, b"")

    assert not widget.watermark_switch.isChecked() and not widget.watermark_switch.isEnabled()
    assert widget._build_plan().draft.watermark == 0

    video = tmp_path / "p2.mp4"
    video.write_bytes(b"\0")
    widget._append_videos([video])
    assert widget._editing is not None and widget.watermark_switch.isEnabled()
    widget.watermark_switch.setChecked(True)
    assert widget._build_plan().draft.watermark == 1

    widget._parts = widget._parts[:1]  # the new video is taken out again
    widget._render_parts()
    assert not widget.watermark_switch.isEnabled() and not widget.watermark_switch.isChecked()


def test_edit_of_an_archive_without_watermark_state_leaves_it_out(page) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    widget._enter_edit_mode("BV1xx", ArchiveDraft(title="旧", tid=24, tags=["a"], aid=1, cover="u",
                                                  videos=[VideoPart("n1", "P1", cid=1)]), b"")

    assert "watermark" not in widget._build_plan().draft.to_payload()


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
        assert widget.account_status.text() == "Signed in · shared with step 1"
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


def test_collection_edit_opens_the_archive_and_keeps_unsaved_order(page, monkeypatch) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from krok_helper.bilibili_publish.collection_panel import _EPISODE_ACTIONS

    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    widget._switch_mode("collections")
    panel = widget.collections_panel
    calls[-1][2](_collections())
    calls[-1][2](_episodes())
    panel._move(2, -1)
    episodes = panel.episode_list
    episodes.resize(650, 220)
    position = next(i for i, (key, _, _) in enumerate(_EPISODE_ACTIONS) if key == "edit")
    button = episodes._button_rect(episodes.slot_rect(1), position)
    QTest.mouseClick(episodes, Qt.MouseButton.LeftButton, pos=button.center())
    draft = ArchiveDraft(title="原稿标题", tid=31, aid=103, videos=[VideoPart("n1", "P1", cid=5)])
    requests = []
    monkeypatch.setattr(widget, "_session", lambda: None)
    monkeypatch.setattr(page_module.CreatorApi, "load_draft",
                        lambda self, **kw: requests.append(kw) or draft)
    _, runner, done = calls[-1]
    done(runner(None))
    assert requests == [{"bvid": "BV3"}]
    assert widget.stack.currentWidget() is widget.compose_page
    assert widget._editing is draft and widget._editing_bvid == "BV3"
    assert widget.title_edit.text() == "原稿标题" and widget._parts[0].existing.cid == 5
    widget._switch_mode("collections")
    assert [e.id for e in panel._episodes] == [1, 3, 2] and panel._order_changed()


def test_collection_edit_uses_aid_and_ignores_stale_or_joint_drafts(page, monkeypatch) -> None:
    from dataclasses import replace

    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    widget._switch_mode("collections")
    panel = widget.collections_panel
    episodes = _episodes()
    panel._set_episodes([episodes[0], replace(episodes[1], bvid=""), replace(episodes[2], bvid="", aid=0)])
    assert not panel.episode_list.action_enabled(2, "edit")
    info = []
    monkeypatch.setattr(page_module, "show_fluent_info", lambda _parent, message: info.append(message))
    panel.episode_list.trigger(0, "edit")
    old = calls[-1][2]
    panel.episode_list.trigger(1, "edit")
    old((ArchiveDraft(title="旧", tid=31, aid=101), b"", b""))
    assert widget._editing is None
    joint = ArchiveDraft(title="联合", tid=31, aid=102, extra={"staffs": [{"mid": 5}]})
    calls[-1][2]((joint, b"", b""))
    assert widget.stack.currentWidget() is panel and "联合投稿" in info[0]
    monkeypatch.setattr(widget, "_session", lambda: None)
    monkeypatch.setattr(page_module.CreatorApi, "load_draft",
                        lambda self, *, aid: ArchiveDraft(title="稿件", tid=31, aid=aid))
    panel.episode_list.trigger(1, "edit")
    _, runner, done = calls[-1]
    done(runner(None))
    assert widget._editing_bvid == "av102" and widget._editing.aid == 102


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


def test_archive_cover_opens_but_title_only_selects_text(page) -> None:
    from PyQt6.QtCore import QEvent, QPoint, Qt
    from PyQt6.QtTest import QTest

    from krok_helper.bilibili_publish.widgets import ArchiveRow

    widget, _calls = page
    row = ArchiveRow(ArchiveSummary(1, "BV1own", "可以复制的标题", "", 0, "已通过", 5, mid=7), False, widget)
    row.resize(900, 140)
    row.show()
    opened: list = []
    row.openRequested.connect(lambda: opened.append(row.archive.bvid))
    assert not row.toolTip()
    assert row.link_button.accessibleName() == "在浏览器中打开"
    assert row.title_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    assert row.time_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    wait = QApplication.doubleClickInterval() + 100

    QTest.mouseClick(row.thumbnail, Qt.MouseButton.LeftButton)
    assert opened == ["BV1own"]  # the cover opens immediately

    QTest.mouseClick(row.edit_button, Qt.MouseButton.LeftButton)  # disabled: someone else's joint upload
    assert opened == ["BV1own"]

    title = row.title_label
    QTest.mouseClick(title, Qt.MouseButton.LeftButton, pos=QPoint(10, 8))
    assert not row._pending_open.isActive()
    QTest.qWait(wait)
    assert opened == ["BV1own"]

    QTest.mouseDClick(title, Qt.MouseButton.LeftButton, pos=QPoint(10, 8))
    QTest.qWait(wait)
    assert title.hasSelectedText() and opened == ["BV1own"]  # selecting a word does not open

    title.setSelection(0, 0)  # pressing inside a selection and moving would start a text drag
    left, right = QPoint(2, 8), QPoint(title.width() - 4, 8)
    held = Qt.MouseButton.LeftButton
    _send_mouse(title, QEvent.Type.MouseButtonPress, left, held)
    _send_mouse(title, QEvent.Type.MouseMove, right, held)
    _send_mouse(title, QEvent.Type.MouseButtonRelease, right, Qt.MouseButton.NoButton)
    QTest.qWait(wait)
    assert title.hasSelectedText() and opened == ["BV1own"]  # dragging selects text

    QTest.mouseClick(title, Qt.MouseButton.LeftButton, pos=QPoint(10, 8))
    QTest.qWait(wait)
    assert opened == ["BV1own"]  # that click only cleared the selection

    row.set_archive(ArchiveSummary(2, "", "没有 BV 号", "", 0, "审核中", 0, mid=7), True)
    assert row.link_button.isHidden() and row.bvid_label.isHidden()
    assert not row.thumbnail.toolTip()
    QTest.mouseClick(row.thumbnail, Qt.MouseButton.LeftButton)
    QTest.mouseClick(title, Qt.MouseButton.LeftButton, pos=left)
    assert not row._pending_open.isActive()
    assert opened == ["BV1own"]
    row.deleteLater()


def test_archive_whitespace_and_metadata_are_not_links(page, qtbot):
    from PyQt6.QtCore import QEvent, QPoint, Qt
    from PyQt6.QtTest import QTest

    from krok_helper.bilibili_publish.widgets import ArchiveRow

    archive = ArchiveSummary(1, "BV1own", "第一行标题\n短", "", -4, "未通过", 1,
                             reject_reason="退回原因", is_joint=True, views=23)
    row = ArchiveRow(archive, False)
    qtbot.addWidget(row)
    row.resize(900, 160)
    row.show()
    QApplication.processEvents()
    opened = []
    row.openRequested.connect(lambda: opened.append(True))
    left = Qt.MouseButton.LeftButton
    title = row.title_label
    assert row.cursor().shape() == Qt.CursorShape.ArrowCursor
    for target in (row, row.time_label, row.status_badge, row.joint_badge, row.reason_label,
                   row._stat_widgets[0][0].label, row.delete_button):
        QTest.mouseClick(target, left)
        assert not row._pending_open.isActive()
    x = title.fontMetrics().horizontalAdvance("第一行")
    text, blank = QPoint(x, 8), QPoint(x, title.height() - 6)
    for point in (text, blank):
        _send_mouse(title, QEvent.Type.MouseMove, point, Qt.MouseButton.NoButton)
        assert title.cursor().shape() == Qt.CursorShape.IBeamCursor
        QTest.mouseClick(title, left, pos=point)
        assert not row._pending_open.isActive()
    QTest.mouseClick(row.thumbnail, Qt.MouseButton.RightButton)
    QTest.mousePress(row.thumbnail, left, pos=QPoint(5, 5))
    QTest.mouseRelease(row.thumbnail, left, pos=QPoint(60, 60))
    assert not opened


def test_archive_bv_link_opens_only_the_current_video(page, monkeypatch, qtbot):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    widget, _calls = page
    urls = []
    monkeypatch.setattr("webbrowser.open", urls.append)
    row = widget._new_archive_row(ArchiveSummary(1, "BV1first", "稿件", "", 0, "", 0))
    assert row.time_label.isHidden()
    assert row.bvid_label.text() == "BV1first"
    assert row.bvid_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    left = Qt.MouseButton.LeftButton
    QTest.mouseClick(row.bvid_label, left, pos=QPoint(5, 6))
    qtbot.waitUntil(lambda: bool(urls))
    assert urls == ["https://www.bilibili.com/video/BV1first"]
    QTest.mouseClick(row.bvid_label, left, pos=QPoint(5, 6))
    assert row._pending_open.isActive()
    row.set_archive(ArchiveSummary(2, "BV1second", "另一个稿件", "", 0, "", 1), True)
    assert not row._pending_open.isActive()
    assert row.bvid_label.text() == "BV1second" and "BV1second" not in row.time_label.text()
    QTest.mouseDClick(row.bvid_label, left, pos=QPoint(5, 6))
    assert row.bvid_label.hasSelectedText() and not row._pending_open.isActive()
    row.link_button.click()
    assert urls == ["https://www.bilibili.com/video/BV1first", "https://www.bilibili.com/video/BV1second"]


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


def test_workflow_reset_keeps_draft_and_continues_upload_queue(page, tmp_path, monkeypatch) -> None:
    from krok_helper import gui_qt

    widget, _calls = page
    videos = [tmp_path / "a.mp4", tmp_path / "b.mp4"]
    for path in videos:
        path.write_bytes(b"0123456789")
    widget.add_videos(videos)
    widget.title_edit.setText("上一首")
    widget._on_metadata_loaded(_metadata())
    first, second = widget._uploads
    widget._on_upload_progress(first, 5)
    assert widget.is_uploading()

    shown = []
    local_page = SimpleNamespace(reset_workflow_state=lambda: None)
    store = SimpleNamespace(project=object())
    app = SimpleNamespace(
        lyrics_timing_page=SimpleNamespace(
            editorInterface=SimpleNamespace(_on_new_project=lambda: setattr(store, "project", object())),
            _store=store, has_unsaved_changes=lambda: False, switchTo=lambda _page: None,
        ),
        subtitle_render_page=SimpleNamespace(
            has_unsaved_changes=lambda: False, reset_workflow_state=lambda: True,
        ),
        video_download_page=local_page, align_page=local_page, audio_separation_page=local_page,
        audio_merge_page=local_page, lyrics_page=local_page, hires_page=local_page,
        publish_page=widget,
        is_publish_module_visible=lambda: True,
        _show_module=shown.append,
    )
    app._active_update_task_labels = lambda **kw: gui_qt.KrokHelperQtApp._active_update_task_labels(app, **kw)
    monkeypatch.setattr(gui_qt, "ask_fluent_confirm", lambda *_a, **_kw: True)
    monkeypatch.setattr(gui_qt, "show_fluent_info", lambda _app, message, **_kw: pytest.fail(str(message)))
    gui_qt.KrokHelperQtApp._reset_workflow(app)

    assert shown == [gui_qt.WORKFLOW_VIDEO_DOWNLOAD]
    assert widget.title_edit.text() == "上一首"
    assert widget._part_rows[0].progress.value() == 500
    assert not first.cancel.is_set()
    widget._on_upload_done(first, VideoPart("n_a", "a"))
    assert widget._parts[0].uploaded.filename == "n_a"
    assert second.status == "uploading"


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


def test_archive_search_tracks_status_pages_and_ignores_old_replies(page, monkeypatch, qtbot) -> None:
    from PyQt6.QtCore import Qt
    from krok_helper.bilibili_publish.models import ArchivePage

    widget, calls = page
    monkeypatch.setattr(widget, "_session", lambda: None)
    monkeypatch.setattr(page_module.CreatorApi, "archives",
                        lambda self, status, page, size, *, keyword: (status, page, keyword))
    widget._on_metadata_loaded(_metadata())
    initial = calls[-1][2]
    search = widget.archive_search
    search.setText("  演唱会  ")
    qtbot.keyClick(search, Qt.Key.Key_Return)
    assert calls[-1][1](None) == (page_module.ARCHIVE_STATUS_ALL, 1, "演唱会")
    old = calls[-1][2]
    widget._select_status("pubed")
    assert calls[-1][1](None) == ("pubed", 1, "演唱会")
    match = ArchiveSummary(42, "BV42", "演唱会", "", 0, "", 5, mid=7)
    calls[-1][2](ArchivePage((match,), 1, 20, 21, {"pubed": 21}))
    widget.pagination.next_button.click()
    assert calls[-1][1](None) == ("pubed", 2, "演唱会")
    calls[-1][2](ArchivePage((match,), 2, 20, 21))
    search.setText("BV1xx")
    search.searchButton.click()
    assert calls[-1][1](None) == ("pubed", 1, "BV1xx")
    assert not widget._archives and widget.pagination.pages == 1
    calls[-1][2](ArchivePage((), 1, 20, 0))
    initial(ArchivePage((match,), 1, 20, 42, {"pubed": 42}))
    old(ArchivePage((match,), 1, 20, 21, {"pubed": 21}))
    assert not widget._archives and not widget._archive_counts
    assert widget.archive_empty.title_label.text() == "没有找到匹配的稿件"
    try:
        for language, placeholder in (("en_US", "Search by title or BV ID"), ("ja_JP", "投稿タイトルまたは BV 番号で検索")):
            apply_language(language)
            widget.retranslate_ui()
            assert search.placeholderText() == placeholder and search.text() == "BV1xx"
    finally:
        apply_language("zh_CN")
        widget.retranslate_ui()
    search.clearButton.click()
    assert calls[-1][1](None) == ("pubed", 1, "")
    search.setText("下一首")
    qtbot.waitUntil(lambda: search.keyword == "下一首")
    assert calls[-1][1](None) == ("pubed", 1, "下一首")
    widget._on_account_changed()
    assert not search.text() and not search.keyword


def test_archive_search_failure_can_refresh_the_same_query(page, monkeypatch) -> None:
    from krok_helper.bilibili_publish.models import ArchivePage

    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    jobs = []
    monkeypatch.setattr(widget, "_run", lambda runner, done, failed: jobs.append((done, failed)))
    widget.archive_search.setText("翻唱")
    widget.archive_search.search()
    jobs[0][1]("连接超时")
    assert "连接超时" in widget.archive_empty.hint_label.text()
    widget.reload_archives_button.click()
    assert widget.archive_search.keyword == "翻唱"
    jobs[1][0](ArchivePage((), 1, 20, 0))
    assert widget.archive_empty.title_label.text() == "没有找到匹配的稿件"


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

    from strange_uta_game.frontend.middle_autoscroll import install_middle_autoscroll

    from krok_helper.bilibili_publish.api import CollectionEpisode

    widget, _calls = page
    panel = widget.collections_panel
    widget._switch_mode("collections")
    widget.resize(1200, 800)
    widget.show()
    panel._set_episodes([CollectionEpisode(i, f"t{i}", f"稿件{i}", i, f"BV{i}", 0, i) for i in range(1, 200)])
    panel.detail.show()
    QApplication.processEvents()
    scroller = install_middle_autoscroll()
    from qfluentwidgets import ScrollArea
    assert isinstance(panel.episode_scroll, ScrollArea)
    assert panel.episode_list.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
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
    mouse(QEvent.Type.MouseButtonRelease, Qt.MouseButton.LeftButton)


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


def _make_persisted_page(tmp_path, monkeypatch):
    from krok_helper import settings as settings_module

    monkeypatch.setenv(settings_module.SETTINGS_DIR_ENV, str(tmp_path / "cfg"))
    settings_module._reset_raw_settings_text_cache()

    def build() -> tuple[BilibiliPublishPage, settings_module.AppSettings]:
        app_settings = settings_module.load_app_settings()
        host = SimpleNamespace(
            settings=app_settings,
            track_background_task=lambda task: task,
            resolve_ffmpeg_dir=lambda: None,
            bilibili_cookie_manager=lambda: None,
            open_bilibili_login=lambda: None,
        )
        widget = BilibiliPublishPage(host)
        monkeypatch.setattr(widget, "_run", lambda *_a, **_kw: None)
        return widget, app_settings

    return build


def test_info_card_labels_align_with_controls(page) -> None:
    widget, _calls = page
    widget.tag_editor.add_tag("ニコカラ")
    widget.tag_editor.toggle_pin("ニコカラ", True)
    widget.resize(1200, 800)
    widget.show()
    QApplication.processEvents()

    for label, control in (
        (widget.title_field_label, widget.title_edit),
        (widget.type_field_label, widget.original_radio),
        (widget.partition_field_label, widget.partition_parent_combo),
        (widget.tag_field_label, widget.tag_editor.input),
    ):
        label_center = label.mapTo(widget, label.rect().topLeft()).y() + label.height() / 2
        control_center = control.mapTo(widget, control.rect().topLeft()).y() + control.height() / 2
        assert abs(label_center - control_center) <= 2.0


def test_schedule_picker_popups_disable_dwm_frame(page, monkeypatch) -> None:
    from qfluentwidgets.components.date_time.calendar_view import CalendarView
    from qfluentwidgets.components.date_time.picker_base import PickerPanel

    from krok_helper import ui_kit

    seen: list[str] = []
    monkeypatch.setattr(ui_kit, "disable_dwm_popup_frame", lambda widget: seen.append(type(widget).__name__))

    cv = CalendarView()
    cv.show()
    pp = PickerPanel()
    pp.show()
    QApplication.processEvents()
    cv.close()
    pp.close()
    cv.deleteLater()
    pp.deleteLater()

    assert "CalendarView" in seen
    assert "PickerPanel" in seen


def test_partition_memory_persists_across_restarts_and_ignores_edit_mode(tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.api import HumanType

    QApplication.instance() or QApplication([])
    build = _make_persisted_page(tmp_path, monkeypatch)

    # New flat human_types mode
    page1, settings1 = build()
    meta_flat = _metadata()
    meta_flat.human_types = [HumanType(1003, "音乐"), HumanType(1005, "动画")]
    page1._on_metadata_loaded(meta_flat)
    page1.partition_parent_combo.setCurrentIndex(1)  # 1003 音乐
    assert settings1.bilibili_publish["last_human_type"] == 1003

    # Editing an archive with another partition must not overwrite compose memory
    draft = ArchiveDraft(title="旧", tid=31, tags=["a"], aid=1, extra={"human_type2": 1005})
    page1._enter_edit_mode("BV1xx", draft, b"")
    assert page1.partition_parent_combo.currentData() == 1005
    assert settings1.bilibili_publish["last_human_type"] == 1003
    page1._leave_edit_mode()
    assert page1.partition_parent_combo.currentData() == 1003
    page1.deleteLater()

    # Fresh page after restart restores 1003 once metadata arrives
    page2, _settings2 = build()
    page2._on_metadata_loaded(meta_flat)
    assert page2.partition_parent_combo.currentData() == 1003
    page2.deleteLater()

    # Legacy two-level partition mode
    page3, settings3 = build()
    page3._on_metadata_loaded(_metadata())
    page3.partition_parent_combo.setCurrentIndex(2)  # 动画
    page3.partition_combo.setCurrentIndex(1)  # tid 24 MAD·AMV
    assert settings3.bilibili_publish["last_tid"] == 24
    page3._clear_form()
    assert page3.partition_combo.currentData() == 24
    page3.deleteLater()

    page4, _settings4 = build()
    page4._on_metadata_loaded(_metadata())
    assert page4.partition_combo.currentData() == 24
    page4.deleteLater()


def test_pinned_tags_persist_across_restarts_and_survive_clear_form(tmp_path, monkeypatch) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    QApplication.instance() or QApplication([])
    build = _make_persisted_page(tmp_path, monkeypatch)

    page1, settings1 = build()
    page1.tag_editor.add_tag("ニコカラ")
    page1.tag_editor.add_tag("临时标签")
    assert [p.text for p in page1.tag_editor._selected_pills] == ["ニコカラ", "临时标签"]

    # Pinning an already-selected tag keeps it selected and persists it
    chip_map = {chip.text: chip for chip in page1.tag_editor._chip_widgets}
    chip_map["ニコカラ"].pin_button.click()
    assert page1.tag_editor.pinned_tags() == ["ニコカラ"]
    assert page1.tag_editor.tags() == ["ニコカラ", "临时标签"]
    assert settings1.bilibili_publish["pinned_tags"] == ["ニコカラ"]
    chip_map = {chip.text: chip for chip in page1.tag_editor._chip_widgets}
    assert chip_map["ニコカラ"].selected and chip_map["ニコカラ"].pinned
    assert chip_map["临时标签"].selected and not chip_map["临时标签"].pinned

    # Single click on the chip body toggles selection off and back on
    page1.resize(1200, 800)
    page1.show()
    QApplication.processEvents()
    chip = next(c for c in page1.tag_editor._chip_widgets if c.text == "ニコカラ")
    QTest.mouseClick(chip, Qt.MouseButton.LeftButton, pos=chip.label.geometry().center())
    assert page1.tag_editor.tags() == ["临时标签"]
    assert [p.text for p in page1.tag_editor._selected_pills] == ["临时标签"]
    chip = next(c for c in page1.tag_editor._chip_widgets if c.text == "ニコカラ")
    assert chip.pinned and not chip.selected

    QTest.mouseClick(chip, Qt.MouseButton.LeftButton, pos=chip.label.geometry().center())
    assert page1.tag_editor.tags() == ["临时标签", "ニコカラ"]
    assert [p.text for p in page1.tag_editor._selected_pills] == ["临时标签", "ニコカラ"]

    # Closing an unpinned pill inside the input box removes it completely
    temp_pill = next(p for p in page1.tag_editor._selected_pills if p.text == "临时标签")
    temp_pill.close_button.click()
    assert page1.tag_editor.tags() == ["ニコカラ"]
    assert "临时标签" not in page1.tag_editor.pool_tags()

    # Recommended tags stay visible and toggle selection on click
    page1._suggested_tags = ["ニコカラ", "日语"]
    page1._render_suggested_tags()
    from krok_helper.bilibili_publish.widgets import SuggestedTagButton

    rec_buttons = {btn.tag: btn for btn in page1.recommend_host.findChildren(SuggestedTagButton) if btn.isVisibleTo(page1.recommend_host)}
    assert rec_buttons["ニコカラ"].selected and not rec_buttons["日语"].selected
    rec_buttons["日语"].click()
    assert page1.tag_editor.tags() == ["ニコカラ", "日语"]

    # Clearing form keeps pinned tags unselected and drops temporary ones
    page1._clear_form()
    assert page1.tag_editor.tags() == []
    assert page1.tag_editor._selected_pills == []
    assert page1.tag_editor.pinned_tags() == ["ニコカラ"]
    assert len(page1.tag_editor._chip_widgets) == 1
    assert page1.tag_editor._chip_widgets[0].pinned and not page1.tag_editor._chip_widgets[0].selected

    # Edit mode loads archive's tags while keeping pinned tags intact
    page1._on_metadata_loaded(_metadata())
    page1._enter_edit_mode("BV1xx", ArchiveDraft(title="旧", tid=24, tags=["归档标签"], aid=1), b"")
    assert page1.tag_editor.tags() == ["归档标签"]
    assert [p.text for p in page1.tag_editor._selected_pills] == ["归档标签"]
    assert page1.tag_editor.pinned_tags() == ["ニコカラ"]
    page1._leave_edit_mode()
    assert page1.tag_editor.tags() == []
    assert page1.tag_editor.pinned_tags() == ["ニコカラ"]
    page1.deleteLater()

    # Fresh page after restart shows pinned tags unselected by default
    page2, settings2 = build()
    assert page2.tag_editor.tags() == []
    assert page2.tag_editor._selected_pills == []
    assert page2.tag_editor.pinned_tags() == ["ニコカラ"]
    assert page2.tag_editor._chip_widgets[0].pinned and not page2.tag_editor._chip_widgets[0].selected

    # Unpinning an unselected tag must keep it visible in the bar (not delete it immediately)
    page2.tag_editor._chip_widgets[0].pin_button.click()
    assert page2.tag_editor.pinned_tags() == []
    assert settings2.bilibili_publish["pinned_tags"] == []
    assert page2.tag_editor.pool_tags() == ["ニコカラ"]
    assert not page2.tag_editor._chip_widgets[0].pinned and not page2.tag_editor._chip_widgets[0].selected
    assert page2.tag_editor._chip_widgets[0].dismiss_button is not None

    # Re-pinning and selecting works right in place; unpinning while selected also keeps it
    page2.tag_editor._chip_widgets[0].pin_button.click()
    assert page2.tag_editor.pinned_tags() == ["ニコカラ"]
    page2.tag_editor.toggle_select("ニコカラ")
    assert page2.tag_editor.tags() == ["ニコカラ"]
    assert [p.text for p in page2.tag_editor._selected_pills] == ["ニコカラ"]
    page2.tag_editor._chip_widgets[0].pin_button.click()
    assert page2.tag_editor.pinned_tags() == []
    assert settings2.bilibili_publish["pinned_tags"] == []
    assert page2.tag_editor.tags() == ["ニコカラ"]
    page2.deleteLater()


def test_time_picker_applies_on_outside_dismiss_and_cancels_on_x(page) -> None:
    from PyQt6.QtCore import QTime

    widget, _calls = page
    widget.schedule_switch.setChecked(True)
    widget.show()
    QApplication.processEvents()
    picker = widget.schedule_time
    picker.setTime(QTime(10, 15))

    # Dismissing the popup without clicking ✓ or × (simulating clicking outside) commits the scrolled time
    picker._showPanel()
    panel = picker._active_panel
    panel.setValue(["18", "45"])
    panel.hide()
    QApplication.processEvents()
    assert picker.getTime() == QTime(18, 45)
    panel.deleteLater()

    # Clicking × cancels without applying
    picker._showPanel()
    panel2 = picker._active_panel
    panel2.setValue(["23", "59"])
    panel2.cancelButton.click()
    panel2.hide()
    QApplication.processEvents()
    assert picker.getTime() == QTime(18, 45)
    panel2.deleteLater()

    # Pressing Esc also cancels without applying
    picker._showPanel()
    panel_esc = picker._active_panel
    panel_esc.setValue(["22", "10"])
    QApplication.sendEvent(panel_esc, _escape())
    panel_esc.hide()
    QApplication.processEvents()
    assert picker.getTime() == QTime(18, 45)
    panel_esc.deleteLater()

    # Clicking ✓ applies cleanly
    picker._showPanel()
    panel3 = picker._active_panel
    panel3.setValue(["9", "30"])
    panel3.yesButton.click()
    panel3.hide()
    QApplication.processEvents()
    assert picker.getTime() == QTime(9, 30)
    panel3.deleteLater()


def test_title_template_auto_fills_and_respects_manual_edits(tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.presets import (
        PublishPreferences,
        PublishTemplatesDialog,
        TitleTemplate,
        render_template,
    )

    assert render_template("【KTV】{filename} {unknown} {bad", {"filename": "曲名"}) == "【KTV】曲名 {unknown} {bad"
    # Single-pass substitution must not double-expand tokens inside values
    assert render_template("{filename}-{date}", {"filename": "{date}", "date": "2026-12-09"}) == "{date}-2026-12-09"

    QApplication.instance() or QApplication([])
    build = _make_persisted_page(tmp_path, monkeypatch)

    page1, settings1 = build()
    dialog = PublishTemplatesDialog(page1, page1._prefs, initial_tab="title", sample_filename="示例")
    dialog._add_title_template()
    dialog.title_name_edit.setText("日文卡拉OK")
    dialog.title_content_edit.setText("【KTV/Hi-Res】{filename}")
    dialog._accept()
    assert dialog.result() == 1
    page1._prefs = dialog.result_prefs
    page1._save_prefs()
    page1._refresh_template_buttons()
    page1._maybe_auto_fill_title()
    dialog.deleteLater()
    assert page1.title_edit.text() == "【KTV/Hi-Res】"
    assert settings1.bilibili_publish["auto_fill_title"] is True
    page1.deleteLater()

    # Restarted page auto-fills prefix and updates with {filename} when video is added
    page2, _settings2 = build()
    assert page2.title_edit.text() == "【KTV/Hi-Res】"
    v1 = tmp_path / "打上花火.mp4"
    v2 = tmp_path / "群青.mp4"
    v1.write_bytes(b"\0")
    v2.write_bytes(b"\0")
    page2.add_videos([v1])
    assert page2.title_edit.text() == "【KTV/Hi-Res】打上花火"

    # Manual edit must not be overwritten by adding more videos
    page2.title_edit.setText("我的自定义标题")
    page2.title_edit.textEdited.emit("我的自定义标题")
    page2.add_videos([v2])
    assert page2.title_edit.text() == "我的自定义标题"

    # Clicking title template button applies default template explicitly
    page2.title_template_button.click()
    assert page2.title_edit.text() == "【KTV/Hi-Res】打上花火"

    # Disabling auto-fill stops auto-fill after clearing
    page2._toggle_auto_fill_title(False)
    page2._clear_form()
    assert page2.title_edit.text() == ""
    page2.deleteLater()


def test_desc_and_dynamic_template_one_click_fill_and_undo(tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.presets import DescTemplate, PublishTemplatesDialog

    QApplication.instance() or QApplication([])
    build = _make_persisted_page(tmp_path, monkeypatch)

    page1, settings1 = build()
    dialog = PublishTemplatesDialog(page1, page1._prefs, initial_tab="desc")
    dialog._add_desc_template()
    dialog.desc_name_edit.setText("通用模板")
    dialog.desc_content_edit.setPlainText("曲名：{title}\n文件：{filename}\n{parts}")
    dialog.dynamic_content_edit.setText("新投稿《{title}》上线啦！")
    dialog._accept()
    assert dialog.result() == 1
    page1._prefs = dialog.result_prefs
    page1._save_prefs()
    page1._refresh_template_buttons()
    dialog.deleteLater()
    assert len(settings1.bilibili_publish["desc_templates"]) == 1
    page1.deleteLater()

    # Restarted page fills both desc and dynamic in one click
    page2, _settings2 = build()
    v1 = tmp_path / "歌_on.mp4"
    v2 = tmp_path / "歌_off.mp4"
    v1.write_bytes(b"\0")
    v2.write_bytes(b"\0")
    page2.add_videos([v1, v2])
    page2.title_edit.setText("【KTV】测试曲")
    page2.desc_edit.setPlainText("旧简介")
    page2.desc_template_button.click()

    assert page2.desc_edit.toPlainText() == "曲名：【KTV】测试曲\n文件：歌_on\nP1 歌_on\nP2 歌_off"
    assert page2.dynamic_edit.text() == "新投稿《【KTV】测试曲》上线啦！"

    # Single-step undo restores previous description
    page2.desc_edit.undo()
    assert page2.desc_edit.toPlainText() == "旧简介"

    # Description-only template preserves existing dynamic text
    desc_only = DescTemplate(id="only", name="仅简介", desc="只有简介：{title}", dynamic="")
    page2._apply_desc_template(desc_only)
    assert page2.desc_edit.toPlainText() == "只有简介：【KTV】测试曲"
    assert page2.dynamic_edit.text() == "新投稿《【KTV】测试曲》上线啦！"

    # Language switch retranslates new controls cleanly
    try:
        apply_language("en_US")
        page2.retranslate_ui()
        assert page2.title_template_button.text() == "Title templates"
        assert page2.desc_template_button.text() == "Fill template"
        apply_language("ja_JP")
        page2.retranslate_ui()
        assert page2.title_template_button.text() == "タイトルテンプレート"
        assert page2.desc_template_button.text() == "テンプレート入力"
    finally:
        apply_language("zh_CN")
        page2.retranslate_ui()
    page2.deleteLater()


def test_hires_handoff_replaces_parts_in_order_and_keeps_filled_details(tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.presets import TitleTemplate

    QApplication.instance() or QApplication([])
    build = _make_persisted_page(tmp_path, monkeypatch)
    page, _settings = build()
    calls: list = []
    monkeypatch.setattr(page, "_run", lambda runner, ok, fail=None, **_kw: calls.append(("run", runner, ok)))
    page._on_metadata_loaded(_metadata())

    # Persist preferences that must survive a new submission
    page._prefs.pinned_tags = ["ニコカラ"]
    page.tag_editor.set_pinned_tags(["ニコカラ"], apply_to_current=False)
    page._prefs.last_tid = 31
    page._prefs.title_templates = [TitleTemplate(id="t1", name="默认", template="【KTV】{filename}")]
    page._prefs.default_title_template_id = "t1"
    page._prefs.auto_fill_title = True

    # Populate an existing draft (with an active upload) and switch to another tab
    old_video = tmp_path / "old.mkv"
    old_video.write_bytes(b"\0" * 10)
    page.add_videos([old_video])
    old_upload = page._uploads[0]
    assert old_upload.status == "uploading"
    page.title_edit.setText("旧稿件标题")
    page.title_edit.textEdited.emit("旧稿件标题")
    page.desc_edit.setPlainText("旧简介")
    page.dynamic_edit.setText("旧动态")
    page.tag_editor.set_tags(["ニコカラ", "临时标签"])
    page._set_cover(_jpeg(1280, 720))
    page._switch_mode("manage")
    assert page.stack.currentWidget() is page.manage_page
    partition_before = page.partition_combo.currentData()

    # Hand off 3 Hi-Res outputs in order
    p1 = tmp_path / "新歌_on.mkv"
    p2 = tmp_path / "新歌_off1.mkv"
    p3 = tmp_path / "新歌_off2.mkv"
    for p in (p1, p2, p3):
        p.write_bytes(b"\0" * 16)

    added = page.add_videos([p1, p2, p3], hires=True)

    assert added == 3
    assert old_upload.cancel.is_set()
    assert page.stack.currentWidget() is page.compose_page
    assert [part.path for part in page._parts] == [p1, p2, p3]
    assert [part.title for part in page._parts] == ["新歌_on", "新歌_off1", "新歌_off2"]
    # Details filled in before mixing finished are kept; only the 分P are replaced
    assert page.title_edit.text() == "旧稿件标题"
    assert page.desc_edit.toPlainText() == "旧简介"
    assert page.dynamic_edit.text() == "旧动态"
    assert page._cover_image != b""
    assert page.tag_editor.tags() == ["ニコカラ", "临时标签"]
    assert page.tag_editor.pinned_tags() == ["ニコカラ"]
    assert page.partition_combo.currentData() == partition_before
    assert page.lossless_switch.isChecked()
    # Uploads queued in exact 分P order, starting with P1
    assert [u.part.path for u in page._uploads] == [p1, p2, p3]
    assert [u.status for u in page._uploads] == ["uploading", "queued", "queued"]
    page._on_upload_done(page._uploads[0], VideoPart("f1", "新歌_on"))
    assert [u.status for u in page._uploads] == ["done", "uploading", "queued"]
    page._on_upload_done(page._uploads[1], VideoPart("f2", "新歌_off1"))
    assert [u.status for u in page._uploads] == ["done", "done", "uploading"]
    page.deleteLater()


def test_hires_handoff_refreshes_titles_that_only_followed_the_old_video(tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.presets import TitleTemplate

    QApplication.instance() or QApplication([])
    build = _make_persisted_page(tmp_path, monkeypatch)
    page, _settings = build()
    monkeypatch.setattr(page, "_run", lambda *_a, **_kw: None)
    page._on_metadata_loaded(_metadata())
    page._prefs.title_templates = [TitleTemplate(id="t1", name="默认", template="【KTV】{filename}")]
    page._prefs.default_title_template_id = "t1"
    page._prefs.auto_fill_title = True

    old_video = tmp_path / "旧歌.mkv"
    new_video = tmp_path / "新歌.mkv"
    for video in (old_video, new_video):
        video.write_bytes(b"\0" * 8)
    page.add_videos([old_video])
    assert page.title_edit.text() == "【KTV】旧歌"
    page.desc_edit.setPlainText("先写好的简介")

    assert page.add_videos([new_video], hires=True) == 1
    assert [part.path for part in page._parts] == [new_video]
    assert page.title_edit.text() == "【KTV】新歌"
    assert page.desc_edit.toPlainText() == "先写好的简介"

    # Without a title template the fallback title is the file name; it follows the new video too
    page._prefs.auto_fill_title = False
    newer_video = tmp_path / "更新的歌.mkv"
    newer_video.write_bytes(b"\0" * 8)
    page._remove_part(0)
    page.title_edit.clear()
    page._auto_filled_title = None
    page.add_videos([new_video])
    assert page.title_edit.text() == "新歌"
    assert page.add_videos([newer_video], hires=True) == 1
    assert page.title_edit.text() == "更新的歌"
    page.deleteLater()


def test_hires_handoff_while_editing_an_archive_starts_a_clean_submission(tmp_path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    build = _make_persisted_page(tmp_path, monkeypatch)
    page, _settings = build()
    monkeypatch.setattr(page, "_run", lambda *_a, **_kw: None)
    page._on_metadata_loaded(_metadata())
    page._enter_edit_mode("BV1abc", ArchiveDraft(title="编辑中", tid=24, tags=["旧标签"], aid=10), b"")
    page.desc_edit.setPlainText("已发布稿件的简介")

    video = tmp_path / "新歌_on.mkv"
    video.write_bytes(b"\0" * 8)
    assert page.add_videos([video], hires=True) == 1

    assert page._editing is None
    assert [part.path for part in page._parts] == [video]
    assert page.title_edit.text() != "编辑中"
    assert page.desc_edit.toPlainText() == ""
    assert page.tag_editor.tags() == []
    page.deleteLater()


def test_workflow_reset_restores_fresh_startup_state_while_keeping_prefs(tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.api import (
        ARCHIVE_STATUS_ALL,
        ARCHIVE_STATUS_REJECTED,
        Collection,
        CollectionEpisode,
        CollectionSection,
    )
    from krok_helper.bilibili_publish.models import ArchivePage
    from krok_helper.bilibili_publish.presets import DescTemplate, TitleTemplate

    QApplication.instance() or QApplication([])
    build = _make_persisted_page(tmp_path, monkeypatch)
    page, _settings = build()
    calls: list = []
    monkeypatch.setattr(page, "_run", lambda runner, ok, fail=None, **_kw: calls.append(("run", runner, ok, fail)))

    # Configure persistent preferences that must survive reset
    page._prefs.pinned_tags = ["卡拉OK"]
    page.tag_editor.set_pinned_tags(["卡拉OK"], apply_to_current=False)
    page._prefs.last_tid = 31
    page._prefs.title_templates = [TitleTemplate(id="t1", name="默认", template="【KTV】{filename}")]
    page._prefs.default_title_template_id = "t1"
    page._prefs.auto_fill_title = True
    page._prefs.desc_templates = [DescTemplate(id="d1", name="简介", desc="正文", dynamic="动态")]
    page._prefs.default_desc_template_id = "d1"

    # Simulate an active session across all 3 tabs
    page._on_metadata_loaded(_metadata())
    archive = ArchiveSummary(
        aid=10, bvid="BV1abc", title="旧稿件", cover="https://img/1.jpg",
        state=0, state_desc="已通过", ptime=1_700_000_000, duration=60,
    )
    page._archive_status = ARCHIVE_STATUS_REJECTED
    page.status_filter.setCurrentItem(ARCHIVE_STATUS_REJECTED)
    page._show_archive_page(ArchivePage(items=[archive], page=2, page_size=20, total=40, counts={"pubed": 10}))
    page._archive_cache[(ARCHIVE_STATUS_REJECTED, 2)] = ArchivePage(items=[archive], page=2, page_size=20, total=40)
    page._thumbnails["https://img/1.jpg"] = b"img"

    # Trigger an in-flight archive load whose callback arrives after reset
    page._load_archives(3)
    stale_archive_done = calls[-1][2]

    # Populate collections tab with selection, episodes, covers, and unsaved order
    section = CollectionSection(id=100, title="正片", type=1, season_id=9, episode_count=2)
    collection = Collection(
        id=9, title="合集A", desc="描述", cover="https://img/c.jpg",
        is_end=False, state=0, reject_reason="", sections=(section,),
    )
    page.collections_panel._collections = [collection]
    page.collections_panel._selected_id = 9
    page.collections_panel._loaded_once = True
    page.collections_panel._covers["https://img/c.jpg"] = b"cov"
    page.collections_panel._section = section
    ep1 = CollectionEpisode(id=1, title="P1", archive_title="P1", aid=11, bvid="BV1", cid=101, order=1)
    ep2 = CollectionEpisode(id=2, title="P2", archive_title="P2", aid=12, bvid="BV2", cid=102, order=2)
    page.collections_panel._set_episodes([ep1, ep2])
    page.collections_panel._move(0, 1)
    assert page.collections_panel._order_changed()

    # Fill compose form & switch away from compose tab
    page._enter_edit_mode("BV1abc", ArchiveDraft(title="编辑中", tid=24, tags=["旧标签"], aid=10), b"")
    page.desc_edit.setPlainText("旧简介")
    page.lossless_switch.setChecked(True)
    page._switch_mode("collections")
    assert page.stack.currentWidget() is page.collections_panel

    # Reset workflow!
    page.reset_workflow_state()

    # Sub-tab, compose form, account/metadata cache, manage tab, and collections tab all match fresh startup
    assert page.stack.currentWidget() is page.compose_page
    assert page._editing is None and page._editing_bvid == ""
    assert page._parts == [] and page._uploads == []
    assert page.title_edit.text() == "【KTV】"
    assert page.desc_edit.toPlainText() == ""
    assert page.dynamic_edit.text() == ""
    assert page._cover_image == b""
    assert not page.lossless_switch.isChecked()
    assert page.no_reprint_switch.isChecked()
    assert page._metadata is None and not page._metadata_loading
    assert page.login_button.isVisibleTo(page)
    assert page._archive_status == ARCHIVE_STATUS_ALL
    assert page.status_filter.currentItem() == ARCHIVE_STATUS_ALL
    assert page._archive_page == 1 and page._archive_total == 0
    assert page._archives == [] and page._archive_cache == {} and page._thumbnails == {}
    assert page.collections_panel._collections == []
    assert page.collections_panel._selected_id == 0
    assert page.collections_panel._episodes == []
    assert page.collections_panel._covers == {}
    assert not page.collections_panel._loaded_once
    assert not page.collections_panel._order_changed()

    # Persisted preferences survived reset
    assert page.tag_editor.tags() == []
    assert page.tag_editor.pinned_tags() == ["卡拉OK"]
    assert page._prefs.last_tid == 31
    assert len(page._prefs.title_templates) == 1
    assert len(page._prefs.desc_templates) == 1

    # Stale callback from before reset is ignored
    stale_archive_done(ArchivePage(items=[archive], page=3, page_size=20, total=40, counts={"pubed": 99}))
    assert page._archives == [] and page._archive_cache == {} and page._archive_counts == {}

    # Re-entering Step 7 (metadata reload) restores remembered partition just like fresh startup
    page._on_metadata_loaded(_metadata())
    assert page.partition_combo.currentData() == 31
    page.deleteLater()


def test_cover_sync_choice_is_remembered_even_without_other_changes(page, monkeypatch) -> None:
    from krok_helper.bilibili_publish.cover_editor import CoverLayout

    widget, _calls = page
    widget._set_cover(_jpeg(1600, 900))
    seen = []

    class FakeDialog:
        def __init__(self, _parent, *, layout, video, ffmpeg_dir, run):
            seen.append(layout.synced)
            self.layout_state = layout
            self.changed = False

        def exec(self):
            self.layout_state.synced = False  # only the checkbox was unticked, then 「完成」
            return 1

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_module, "CoverEditorDialog", FakeDialog)
    widget._open_cover_editor()
    widget._open_cover_editor()
    assert seen == [True, False]
    assert widget._prefs.cover_synced is False and widget._cover_layout.synced is False

    widget._clear_form()
    widget._set_cover(_jpeg(1600, 900))  # a new submission's cover keeps the choice
    assert widget._cover_layout.synced is False


def test_cover_dialog_toggle_keeps_boxes_apart_when_unsynced(page) -> None:
    from krok_helper.bilibili_publish.cover_editor import RATIO_HOME, RATIO_WIDE, CoverEditorDialog, CoverLayout

    widget, _calls = page
    dialog = CoverEditorDialog(widget, layout=CoverLayout(source=_jpeg(1920, 1080)), video=None,
                               ffmpeg_dir=None, run=lambda *a: None)
    dialog.sync_check.setChecked(False)
    dialog._activate(RATIO_HOME)
    dialog.zoom_slider.setValue(200)
    dialog._drag(RATIO_HOME, 100, 50)
    assert dialog.layout_state.zooms == {RATIO_WIDE: 1.0, RATIO_HOME: 2.0}
    assert dialog.layout_state.centers[RATIO_WIDE] == (0.5, 0.5)
    assert dialog.layout_state.centers[RATIO_HOME] != (0.5, 0.5)
    dialog.deleteLater()


def test_description_mentions_are_picked_highlighted_and_sent(page) -> None:
    from krok_helper.bilibili_publish.api import MentionUser
    from krok_helper.bilibili_publish.mention_edit import mention_query

    widget, _calls = page
    assert mention_query("感谢 @甲", 5) == (3, "甲")
    assert mention_query("感谢 @甲 乙", 7) is None and mention_query("a@", 2) is None

    edit = widget.desc_edit
    edit.setPlainText("感谢 @甲")
    cursor = edit.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    edit.setTextCursor(cursor)
    assert edit._query == (3, "甲")
    edit.choose(MentionUser("42", "甲乙丙"))
    edit.insertPlainText("的视频，@路人 只是文字")

    assert edit.toPlainText() == "感谢 @甲乙丙 的视频，@路人 只是文字"
    plan = widget._build_plan()
    assert plan.draft.mentions == {"甲乙丙": "42"}
    assert widget._prefs.known_mentions == {"甲乙丙": "42"}

    # A later description (say from a template) links the remembered user again.
    widget._clear_form()
    widget.desc_edit.setPlainText("原作者 @甲乙丙")
    assert widget._build_plan().draft.mentions == {"甲乙丙": "42"}


def test_description_mention_search_runs_in_the_background(page) -> None:
    from krok_helper.bilibili_publish.api import MentionUser

    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    calls.clear()
    widget._search_mentions("甲")
    (_kind, _runner, done), = [call for call in calls if call[0] == "run"]
    shown = []
    widget.desc_edit.show_mention_results = lambda keyword, users: shown.append((keyword, users))
    done([MentionUser("1", "甲")])
    assert shown == [("甲", [MentionUser("1", "甲")])]


def test_topic_choice_goes_into_the_plan_and_clears_with_the_form(page, monkeypatch) -> None:
    from krok_helper.bilibili_publish.api import Topic

    widget, _calls = page
    widget._on_metadata_loaded(_metadata())

    class FakePicker:
        def __init__(self, _parent, *, current, recommend, search, run, staff_unlocks):
            assert staff_unlocks is None  # the account can't start joint submissions at all
            self.result_topic = Topic(7, "卡拉OK挑战", mission_id=9, activity="有奖活动", activity_detail="赢奖品")

        def exec(self):
            return 1

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_module, "TopicPickerDialog", FakePicker)
    widget._choose_topic()
    assert widget.topic_button.text() == "#卡拉OK挑战" and widget.topic_clear_button.isVisibleTo(widget)
    draft = widget._build_plan().draft
    assert (draft.topic_id, draft.topic_name, draft.mission_id) == (7, "卡拉OK挑战", 9)

    widget._clear_form()
    assert widget._topic is None and widget._build_plan().draft.topic_id == 0


class _FakeReuseDialog:
    """Stands in for ArchiveReuseDialog: records what it was offered and ticks ``tick`` (None cancels)."""

    shown: list = []
    tick: tuple[str, ...] | None = None

    def __init__(self, _parent, *, title, fields, skipped):
        self.shown.append((title, list(fields), set(skipped)))
        self.selected_fields = tuple(field.key for field in fields) if self.tick is None else self.tick

    def exec(self):
        return 0 if self.tick == () else 1

    def deleteLater(self):
        pass


@pytest.fixture
def reuse_dialog(monkeypatch):
    monkeypatch.setattr(page_module, "ArchiveReuseDialog", _FakeReuseDialog)
    _FakeReuseDialog.shown = []
    _FakeReuseDialog.tick = None
    return _FakeReuseDialog


def _old_archive_draft() -> ArchiveDraft:
    return ArchiveDraft(
        title="【卡拉OK】旧稿", tid=24, tags=["卡拉OK", "字幕"], desc="原作者 @某人", mentions={"某人": "3"},
        dynamic="动态", copyright=COPYRIGHT_REPRINT, source="BV1old", no_reprint=0, lossless_music=1,
        up_close_reply=True, aid=5, dtime=1_900_000_000, cover="https://old/c.jpg",
        videos=[VideoPart("old", "P1", cid=1)], topic_id=8, topic_name="翻唱", mission_id=0,
    )


def _reuse(widget, calls, draft: ArchiveDraft) -> None:
    archive = ArchiveSummary(aid=5, bvid="BV5", title="旧稿", cover="", state=0, state_desc="", ptime=0, mid=7)
    calls.clear()
    widget._use_archive_as_template(archive)
    (_kind, _runner, done), = [call for call in calls if call[0] == "run"]
    done(draft)


def test_an_archive_fills_a_new_submission_as_a_template(page, tmp_path, reuse_dialog) -> None:
    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    video = tmp_path / "成片.mp4"
    video.write_bytes(b"v")
    widget._append_videos([video])

    _reuse(widget, calls, _old_archive_draft())

    assert widget._editing is None and widget.submit_button.text() == "投稿"
    assert widget.title_edit.text() == "【卡拉OK】旧稿" and widget.partition_combo.currentData() == 24
    plan = widget._build_plan()
    draft = plan.draft
    assert draft.aid is None and draft.dtime is None and draft.cover == "" and draft.videos == []
    assert [part.path for part in plan.parts] == [video]  # the videos already added stay
    assert draft.tags == ["卡拉OK", "字幕"] and draft.mentions == {"某人": "3"}
    assert draft.copyright == COPYRIGHT_REPRINT and draft.source == "BV1old"
    assert draft.lossless_music == 1 and draft.up_close_reply is True
    assert draft.topic_id == 8  # a plain topic carries over; an activity would not


def test_reuse_offers_the_archive_fields_that_have_values(page, reuse_dialog) -> None:
    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    _reuse(widget, calls, _old_archive_draft())

    (title, fields, skipped), = reuse_dialog.shown
    assert title == "【卡拉OK】旧稿" and skipped == set()
    assert [(field.key, field.label, field.value) for field in fields] == [
        ("title", "标题", "【卡拉OK】旧稿"),
        ("copyright", "类型", "转载 · BV1old"),
        ("partition", "分区", "动画 · MAD·AMV"),
        ("tags", "标签", "卡拉OK · 字幕"),
        ("topic", "话题", "#翻唱"),
        ("desc", "简介", "原作者 @某人"),
        ("dynamic", "粉丝动态", "动态"),
        ("settings", "发布设置", "Hi-Res 无损音质 · 关闭评论"),
    ]

    # Empty fields, an activity and a partition the form no longer has are not offered, as on the upload page.
    reuse_dialog.shown.clear()
    _reuse(widget, calls, ArchiveDraft(title="空稿", tid=999, topic_id=3, topic_name="活动", mission_id=4))
    (_title, fields, _skipped), = reuse_dialog.shown
    assert [(field.key, field.value) for field in fields] == [
        ("title", "空稿"), ("copyright", "自制 · 未经作者授权禁止转载"), ("settings", "均未开启")]


def test_reuse_fills_only_the_ticked_fields_and_remembers_the_rest(page, reuse_dialog) -> None:
    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    widget.title_edit.setText("我写的标题")
    widget.desc_edit.setPlainText("我写的简介")
    reuse_dialog.tick = ("partition", "tags")

    _reuse(widget, calls, _old_archive_draft())

    draft = widget._build_plan().draft
    assert widget.title_edit.text() == "我写的标题" and draft.desc == "我写的简介"
    assert draft.tid == 24 and draft.tags == ["卡拉OK", "字幕"]
    assert draft.copyright != COPYRIGHT_REPRINT and draft.lossless_music == 0 and draft.topic_id == 0
    assert widget._prefs.reuse_skipped_fields == ["title", "copyright", "topic", "desc", "dynamic", "settings"]

    # Next time the unticked fields start unticked; one this archive lacks keeps its last choice.
    reuse_dialog.shown.clear()
    reuse_dialog.tick = None
    _reuse(widget, calls, ArchiveDraft(title="新稿", tid=31))
    (_title, fields, skipped), = reuse_dialog.shown
    assert skipped == {"title", "copyright", "topic", "desc", "dynamic", "settings"}
    assert widget._prefs.reuse_skipped_fields == ["topic", "desc", "dynamic"]


def test_cancelling_the_reuse_fields_leaves_the_form(page, reuse_dialog) -> None:
    widget, calls = page
    widget._on_metadata_loaded(_metadata())
    widget.title_edit.setText("我写的标题")
    reuse_dialog.tick = ()

    _reuse(widget, calls, _old_archive_draft())

    assert widget.title_edit.text() == "我写的标题" and widget._build_plan().draft.tags == []
    assert widget._prefs.reuse_skipped_fields == []


def test_reuse_dialog_starts_with_the_remembered_ticks(qtbot) -> None:
    from krok_helper.bilibili_publish.archive_picker import ArchiveReuseDialog, ReuseField

    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = ArchiveReuseDialog(parent, title="旧稿", fields=[
        ReuseField("title", "标题", "旧稿"), ReuseField("tags", "标签", "a · b")], skipped={"title"})
    qtbot.addWidget(dialog)
    assert not dialog.checks["title"].isChecked() and dialog.checks["tags"].isChecked()

    dialog.checks["tags"].setChecked(False)
    assert not dialog.ok_button.isEnabled()  # nothing to fill in
    dialog.checks["title"].setChecked(True)
    dialog.ok_button.click()
    assert dialog.result() and dialog.selected_fields == ("title",)


def test_mention_list_shows_avatars_fetched_in_the_background(page) -> None:
    from krok_helper.bilibili_publish.api import MentionUser

    widget, calls = page
    edit = widget.desc_edit
    edit.setPlainText("@甲")
    cursor = edit.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    edit.setTextCursor(cursor)
    edit.hasFocus = lambda: True
    users = [MentionUser("1", "甲", face="http://i0.hdslb.com/bfs/face/a.jpg"), MentionUser("2", "甲乙")]
    calls.clear()

    edit.show_mention_results("甲", users)
    (_kind, _runner, done), = [call for call in calls if call[0] == "run"]  # only the user with a face
    face = _jpeg(96, 96)
    done({"1": face})
    assert not edit.popup._rows["1"].avatar.isNull()
    assert edit.popup._rows["2"].avatar.isNull()  # no face: the first letter stays

    calls.clear()
    edit.show_mention_results("甲", users)  # a later search shows the kept face at once
    assert not [call for call in calls if call[0] == "run"]
    assert not edit.popup._rows["1"].avatar.isNull()
    edit.close_popup()


def test_desc_templates_keep_their_mentions_across_restarts(tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.api import MentionUser
    from krok_helper.bilibili_publish.presets import PublishTemplatesDialog

    QApplication.instance() or QApplication([])
    build = _make_persisted_page(tmp_path, monkeypatch)

    page1, settings1 = build()
    runs = []
    dialog = PublishTemplatesDialog(
        page1, page1._prefs, initial_tab="desc",
        search_mentions=lambda keyword: [MentionUser("42", "原作者大人")],
        fetch_avatars=lambda users: {}, run=lambda runner, ok, fail=None: runs.append((runner, ok)),
    )
    dialog._add_desc_template()
    edit = dialog.desc_content_edit
    edit.setPlainText("视频剪辑 @原作")
    cursor = edit.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    edit.setTextCursor(cursor)
    dialog._on_mention_search("原作")  # the editor asks the page to look users up
    runner, ok = runs[-1]
    assert runner(None) == [MentionUser("42", "原作者大人")]
    edit.choose(MentionUser("42", "原作者大人"))
    edit.insertPlainText("的作品 {title}")
    dialog._accept()
    page1._prefs = dialog.result_prefs
    page1._save_prefs()
    dialog.deleteLater()
    saved = settings1.bilibili_publish["desc_templates"][0]
    assert saved["desc"] == "视频剪辑 @原作者大人 的作品 {title}" and saved["mentions"] == {"原作者大人": "42"}
    page1.deleteLater()

    # Even with the remembered users gone, the template itself still links its @.
    page2, settings2 = build()
    page2._prefs.known_mentions = {}
    page2.desc_edit.set_known_mentions({})
    page2.title_edit.setText("歌")
    page2._apply_desc_template(page2._prefs.desc_templates[0])
    assert page2.desc_edit.toPlainText() == "视频剪辑 @原作者大人 的作品 歌"
    assert page2._build_plan().draft.mentions == {"原作者大人": "42"}
    page2.deleteLater()


def test_saving_the_description_as_a_template_keeps_its_mentions(page, monkeypatch) -> None:
    from krok_helper.bilibili_publish.api import MentionUser

    widget, _calls = page
    edit = widget.desc_edit
    edit.setPlainText("感谢 @甲")
    cursor = edit.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    edit.setTextCursor(cursor)
    edit.choose(MentionUser("7", "甲乙"))
    seen = {}

    class FakeDialog:
        def __init__(self, _parent, _prefs, **kwargs):
            seen.update(kwargs)

        def exec(self):
            return 0

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_module, "PublishTemplatesDialog", FakeDialog)
    save = next(action for action in widget._build_desc_template_menu().actions()
                if action.text() == "将当前简介与动态保存为模板…")
    save.trigger()
    assert seen["draft_desc"][0] == "感谢 @甲乙 " and seen["draft_mentions"] == {"甲乙": "7"}
    assert seen["run"] is not None and seen["fetch_avatars"] is not None


def _staff_metadata(allowed: bool = True):
    from krok_helper.bilibili_publish.api import StaffConfig

    metadata = _metadata()
    metadata.staff = StaffConfig(allowed=allowed, remaining=6, notice="12月剩余联合投稿发起次数：6次",
                                 max_staff=2, common_titles=("参演", "混音"),
                                 titles_by_tid={31: ("作曲", "混音")})
    return metadata


def test_collaborators_are_added_with_roles_and_go_into_the_plan(page, monkeypatch) -> None:
    from krok_helper.bilibili_publish.models import StaffMember

    widget, _calls = page
    widget._on_metadata_loaded(_staff_metadata())
    widget._select_partition(31)
    seen = []

    class FakePicker:
        """Picks two collaborators in one go: the dialog stays open between them."""

        def __init__(self, _parent, *, titles, search, fetch_avatars, run, add, own_mid, taken):
            seen.append((tuple(titles), own_mid, tuple(taken)))
            self.add = add
            self.accepted = False

        def exec(self):
            assert self.add(StaffMember(348912, "作曲", "凛夜"), b"")
            assert not self.add(StaffMember(348912, "作曲", "凛夜"), b"")  # already in
            assert widget.staff_add_button.isEnabled() and not self.accepted  # room for one more
            assert self.add(StaffMember(9, "混音", "乙"), b"")
            assert self.accepted  # full: the page closes the dialog
            return 1

        def accept(self):
            self.accepted = True

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_module, "StaffPickerDialog", FakePicker)
    assert widget.staff_add_button.isEnabled()
    widget._add_staff()
    assert seen == [(("作曲", "混音"), 7, ())]
    assert not widget.staff_add_button.isEnabled()  # max_staff reached
    assert widget.staff_list.isVisibleTo(widget) and len(widget._staff_rows) == 2

    widget._staff_rows[0].title_combo.setCurrentIndex(1)  # 作曲 → 混音
    widget._staff_rows[1].removeRequested.emit()
    assert widget._build_plan().draft.staff_members == [StaffMember(348912, "混音", "凛夜")]

    widget.reprint_radio.setChecked(True)
    assert not widget.staff_add_button.isEnabled()
    assert widget.staff_row.hint_label.text() == "联合投稿仅支持自制稿件。"

    widget._clear_form()
    assert widget._staff == [] and not widget.staff_list.isVisibleTo(widget)


def test_collaborators_need_a_qualified_account_and_stay_out_of_edits(page) -> None:
    widget, _calls = page
    assert not widget.staff_add_button.isEnabled()  # not signed in yet
    widget._on_metadata_loaded(_staff_metadata(allowed=False))
    assert not widget.staff_add_button.isEnabled()
    assert widget.staff_row.hint_label.text() == "12月剩余联合投稿发起次数：6次"

    widget._on_metadata_loaded(_staff_metadata())
    widget._enter_edit_mode("BV1xx", ArchiveDraft(title="旧", tid=31, tags=["a"], aid=1,
                                                   videos=[VideoPart("n1", "P1", cid=1)]), b"")
    assert not widget.staff_row.isVisibleTo(widget)
    assert widget._build_plan().draft.staff_members == []


def _activity_metadata():
    from krok_helper.bilibili_publish.api import StaffActivity, StaffConfig

    metadata = _metadata()
    metadata.staff = StaffConfig(allowed=False, remaining=6, notice="12月剩余联合投稿发起次数：6次",
                                 max_staff=2, common_titles=("参演", "混音"), titles_by_tid={31: ("作曲", "混音")},
                                 activity_gate=True,
                                 activity_by_tid={31: StaffActivity(frozenset({4071453}), ("演唱", "混音"), 1)})
    return metadata


def test_an_activity_opens_collaborators_and_leaving_it_blocks_the_submission(page, tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.api import Topic
    from krok_helper.bilibili_publish.models import StaffMember

    widget, _calls = page
    widget._on_metadata_loaded(_activity_metadata())
    widget._select_partition(31)
    assert not widget.staff_add_button.isEnabled()
    assert widget.staff_row.hint_label.text() == (
        "在「话题」中选择带「可联合投稿」标记的活动后，可以为本稿件添加合作成员。 12月剩余联合投稿发起次数：6次")

    picked = {}

    class FakeTopicPicker:
        def __init__(self, _parent, *, current, recommend, search, run, staff_unlocks):
            picked["unlocks"] = staff_unlocks
            self.result_topic = Topic(8, "翻唱总动员", mission_id=4071453)

        def exec(self):
            return 1

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_module, "TopicPickerDialog", FakeTopicPicker)
    widget._choose_topic()
    assert picked["unlocks"](Topic(1, "翻唱挑战赛", mission_id=4071453))
    assert not picked["unlocks"](Topic(2, "别的活动", mission_id=5))
    assert widget.staff_add_button.isEnabled()
    assert "本稿件通过所选活动获得联合投稿资格。" in widget.staff_row.hint_label.text()

    offered = []

    class FakeStaffPicker:
        def __init__(self, _parent, *, titles, search, fetch_avatars, run, add, own_mid, taken):
            offered.append(tuple(titles))
            self.add = add

        def exec(self):
            assert self.add(StaffMember(9, "演唱", "乙"), b"")
            return 1

        def accept(self):
            pass

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_module, "StaffPickerDialog", FakeStaffPicker)
    widget._add_staff()
    assert offered == [("演唱", "混音")]  # the partition's roles for this activity
    assert not widget.staff_add_button.isEnabled()  # this activity allows one collaborator

    # Leaving the activity keeps the collaborator, but says why it can't go out and refuses to submit.
    widget._set_topic(None)
    blocker = "所选分区或活动不支持联合投稿，请换成带「可联合投稿」标记的活动，或移除合作成员。"
    assert widget.staff_row.hint_label.text() == blocker
    assert widget.staff_list.isVisibleTo(widget) and not widget.staff_add_button.isEnabled()
    video = tmp_path / "a.mp4"
    video.write_bytes(b"\0" * 10)
    widget.add_videos([video])
    widget.title_edit.setText("歌")
    widget.tag_editor.set_tags(["a"])
    widget._set_cover(_jpeg(1280, 720))
    infos = []
    launched = []
    monkeypatch.setattr(page_module, "show_fluent_info", lambda _parent, text, **_kw: infos.append(text))
    monkeypatch.setattr(widget, "_launch_publish", launched.append)
    widget._start_publish()
    assert infos == [blocker] and not launched and not widget.is_busy()

    widget._staff_rows[0].removeRequested.emit()
    assert widget.staff_row.hint_label.text().startswith("在「话题」中选择带「可联合投稿」标记的活动后")


def test_topic_picker_marks_activities_that_open_joint_submissions(qtbot) -> None:
    from krok_helper.bilibili_publish.api import Topic
    from krok_helper.bilibili_publish.topic_picker import TopicPickerDialog

    parent = QWidget()
    qtbot.addWidget(parent)
    topics = [Topic(1, "翻唱总动员", mission_id=4071453, activity="有奖活动"),
              Topic(2, "别的活动", mission_id=5, activity="有奖活动"), Topic(3, "普通话题")]
    pending = []
    dialog = TopicPickerDialog(parent, current=None, recommend=lambda: topics, search=lambda _kw: [],
                               run=lambda runner, ok, fail=None, **_kw: pending.append((runner, ok)),
                               staff_unlocks=lambda topic: topic.mission_id == 4071453)
    runner, ok = pending.pop()
    ok(runner(None))
    rows = [dialog.list.itemWidget(dialog.list.item(i)) for i in range(dialog.list.count())]
    assert [row.staff_badge is not None for row in rows] == [True, False, False]
    assert rows[0].staff_badge.text() == "可联合投稿"
    dialog.reject()
    dialog.deleteLater()


def test_staff_picker_confirms_partial_matches_before_adding(qtbot) -> None:
    from krok_helper.bilibili_publish.api import StaffCandidate
    from krok_helper.bilibili_publish.staff_picker import StaffPickerDialog

    parent = QWidget()
    qtbot.addWidget(parent)
    answers = {
        "凛": [StaffCandidate(11, "凛夜delin", verified=False), StaffCandidate(12, "小凛", verified=False)],
        "凛夜delin": [StaffCandidate(11, "凛夜delin", can_apply=True)],
        "小凛": [StaffCandidate(12, "小凛", can_apply=False)],
    }
    searched = []

    def search(keyword):
        searched.append(keyword)
        return answers[keyword]

    added = []

    def add(member, face):
        added.append(member)
        return True

    dialog = StaffPickerDialog(parent, titles=("混音",), search=search, fetch_avatars=lambda users: {},
                               run=lambda runner, done, failed=None: done(runner(None)), add=add)
    from qfluentwidgets import ListWidget
    assert isinstance(dialog.list, ListWidget)
    dialog.search_edit.setText("凛")
    dialog._load()
    dialog.list.setCurrentRow(1)
    dialog._accept()
    assert searched[-1] == "小凛" and added == []
    assert dialog.status_label.text() == "无法邀请这位用户为合作成员。"

    dialog.list.setCurrentRow(0)
    dialog._accept()
    assert searched[-1] == "凛夜delin"
    assert [(member.mid, member.title) for member in added] == [(11, "混音")]
    dialog.deleteLater()


def test_staff_picker_stays_open_to_add_the_next_collaborator(qtbot) -> None:
    from krok_helper.bilibili_publish.api import StaffCandidate
    from krok_helper.bilibili_publish.staff_picker import StaffPickerDialog

    parent = QWidget()
    qtbot.addWidget(parent)
    answers = {"甲": [StaffCandidate(21, "甲"), StaffCandidate(22, "甲乙")], "丙": [StaffCandidate(23, "丙")]}
    added = []

    def add(member, face):
        added.append(member.mid)
        return True

    dialog = StaffPickerDialog(parent, titles=("混音", "作曲"), search=lambda keyword: answers[keyword],
                               fetch_avatars=lambda users: {},
                               run=lambda runner, done, failed=None: done(runner(None)), add=add)
    closed = []
    dialog.finished.connect(closed.append)
    dialog.search_edit.setText("甲")
    dialog._load()
    dialog.title_combo.setCurrentIndex(1)
    dialog.list.setCurrentRow(0)
    dialog._accept()
    assert added == [21] and closed == []  # still open for the next one
    assert dialog.status_label.text() == "已添加 甲，可以继续搜索下一位。"
    assert dialog._rows[21].detail.text() == "已添加"
    assert not dialog.ok_button.isEnabled()  # the one just added can't be picked again
    assert dialog.title_combo.currentText() == "作曲"  # the role stays for the next pick

    dialog.list.setCurrentRow(0)
    dialog._accept()
    assert added == [21]
    dialog.list.setCurrentRow(1)
    dialog._accept()
    assert added == [21, 22]

    dialog.search_edit.setText("丙")
    dialog._load()
    dialog.list.setCurrentRow(0)
    dialog._accept()
    assert added == [21, 22, 23]

    dialog.search_edit.setText("甲")
    dialog._load()
    assert dialog._rows[21].detail.text() == "已添加"  # remembered across searches
    dialog.deleteLater()


def test_archive_picker_keeps_loading_own_archives_and_filters(qtbot) -> None:
    from PyQt6.QtCore import Qt

    from krok_helper.bilibili_publish.archive_picker import ArchivePickerDialog
    from krok_helper.bilibili_publish.models import ArchivePage

    parent = QWidget()
    qtbot.addWidget(parent)
    pages = {
        1: ArchivePage((ArchiveSummary(1, "BV1", "卡拉OK 一", "c1", 0, "", 5, mid=7),
                        ArchiveSummary(2, "BV2", "别人的合作", "c2", 0, "", 5, mid=99, is_joint=True)), 1, 2, 3),
        2: ArchivePage((ArchiveSummary(3, "BV3", "混剪", "c3", 0, "", 5, mid=7),), 2, 2, 3),
    }
    loaded, covers_asked = [], []

    def load(page, keyword):
        loaded.append(page)
        if keyword:
            assert keyword == "混"
            return ArchivePage(pages[2].items, 1, 2, 1)
        return pages[page]

    def fetch_covers(urls):
        covers_asked.append(list(urls))
        return {}

    dialog = ArchivePickerDialog(parent, load=load, fetch_covers=fetch_covers,
                                 run=lambda runner, done, failed=None: done(runner(None)), own_mid=7,
                                 covers={"c1": b""})
    assert loaded == [1]  # nothing more until the list is on screen and can tell whether it is filled
    dialog.show()
    qtbot.waitUntil(lambda: loaded == [1, 2])
    titles = lambda: [dialog.list.item(i).data(Qt.ItemDataRole.UserRole).title for i in range(dialog.list.count())]
    # The list does not fill the view, so the next page loads by itself; then the server has no more.
    assert loaded == [1, 2]
    assert titles() == ["卡拉OK 一", "混剪"]  # others' joint submissions cannot be reused
    assert covers_asked == [["c2"], ["c3"]]  # c1 was already cached by the page
    assert dialog.status_label.text() == "已加载 2 / 3 个稿件"

    dialog.filter_edit.setText("混")
    qtbot.keyClick(dialog.filter_edit, Qt.Key.Key_Return)
    assert dialog.isVisible() and titles() == ["混剪"] and loaded == [1, 2, 1]
    dialog._accept()
    assert dialog.result_archive.aid == 3
    dialog.deleteLater()


def test_archive_picker_discards_late_pages_and_errors_after_clearing_search(qtbot) -> None:
    from krok_helper.bilibili_publish.archive_picker import ArchivePickerDialog
    from krok_helper.bilibili_publish.models import ArchivePage

    parent = QWidget()
    qtbot.addWidget(parent)
    jobs = []
    dialog = ArchivePickerDialog(parent, load=lambda page, keyword: None, fetch_covers=lambda urls: {},
                                 run=lambda runner, done, failed: jobs.append((done, failed)), own_mid=7)
    dialog.filter_edit.setText("旧")
    dialog.filter_edit.search()
    dialog.filter_edit.clear()
    jobs[0][0](ArchivePage((ArchiveSummary(1, "BV1", "旧稿", "", 0, "", 0, mid=7),), 1, 20, 1))
    jobs[1][1]("连接超时")
    assert dialog._loading and not dialog.list.count() and not dialog._failed
    jobs[2][0](ArchivePage((), 1, 20, 0))
    assert not dialog._loading and dialog.status_label.text() == "还没有可以复用的稿件。"
    dialog.deleteLater()


def test_archive_picker_waits_for_retry_after_a_failed_page(qtbot) -> None:
    from krok_helper.bilibili_publish.archive_picker import ArchivePickerDialog
    from krok_helper.bilibili_publish.models import ArchivePage

    parent = QWidget()
    qtbot.addWidget(parent)
    answers = iter([ArchivePage((ArchiveSummary(1, "BV1", "一", "", 0, "", 5, mid=7),), 1, 1, 2),
                    RuntimeError("网络错误"), ArchivePage((ArchiveSummary(2, "BV2", "二", "", 0, "", 5, mid=7),), 2, 1, 2)])
    loaded = []

    def load(page, keyword):
        loaded.append(page)
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def run(runner, done, failed=None):
        try:
            result = runner(None)
        except Exception as error:  # noqa: BLE001
            failed(str(error))
        else:
            done(result)

    dialog = ArchivePickerDialog(parent, load=load, fetch_covers=lambda urls: {}, run=run, own_mid=7)
    dialog.show()
    qtbot.waitUntil(lambda: loaded == [1, 2])
    assert loaded == [1, 2] and dialog.status_label.text() == "网络错误"
    assert dialog.more_button.isVisibleTo(dialog)
    dialog._maybe_load_more()  # scrolling does not hammer a failing server
    assert loaded == [1, 2]
    dialog.more_button.click()
    assert loaded == [1, 2, 2] and dialog.list.count() == 2 and not dialog.more_button.isVisibleTo(dialog)
    dialog.deleteLater()


def test_reuse_button_fills_the_form_from_the_chosen_archive(page, monkeypatch) -> None:
    widget, _calls = page
    assert not widget.reuse_archive_button.isEnabled()  # needs the account
    widget._on_metadata_loaded(_metadata())
    assert widget.reuse_archive_button.isEnabled()
    chosen = ArchiveSummary(5, "BV5", "旧稿", "", 0, "", 5, mid=7)

    class FakePicker:
        def __init__(self, _parent, *, load, fetch_covers, run, own_mid, covers):
            assert own_mid == 7
            self.result_archive = chosen

        def exec(self):
            return 1

        def deleteLater(self):
            pass

    used = []
    monkeypatch.setattr(page_module, "ArchivePickerDialog", FakePicker)
    monkeypatch.setattr(widget, "_use_archive_as_template", used.append)
    widget.reuse_archive_button.click()
    assert used == [chosen]

    widget._enter_edit_mode("BV1xx", ArchiveDraft(title="旧", tid=31, tags=["a"], aid=1,
                                                   videos=[VideoPart("n1", "P1", cid=1)]), b"")
    assert not widget.reuse_archive_button.isVisibleTo(widget)


def test_collection_picker_lists_own_archives_page_after_page(qtbot) -> None:
    from krok_helper.bilibili_publish import collection_panel
    from krok_helper.bilibili_publish.models import ArchivePage

    window = QWidget()
    qtbot.addWidget(window)
    pages = {
        1: ArchivePage((ArchiveSummary(1, "BV1", "已在合集", "", 0, "", 5, mid=7),
                        ArchiveSummary(2, "BV2", "二", "", 0, "", 5, mid=7)), 1, 30, 3),
        2: ArchivePage((ArchiveSummary(3, "BV3", "三", "", 0, "", 5, mid=7),), 2, 30, 3),
    }
    requests = []

    class FakeApi:
        def archives(self, status, page, page_size, *, coop=True, keyword=""):
            requests.append((page, page_size, coop))
            if keyword:
                assert page == 1 and keyword == "BV3" and not coop
                return ArchivePage(pages[2].items, 1, 30, 1)
            return pages[page]

    class FakePanel:
        def window(self):
            return window

        def account_mid(self):
            return 7

        def api(self):
            return FakeApi()

        def run(self, runner, ok, fail=None):
            ok(runner(None))

        def thumbnail(self, _url):
            return b""

        def load_thumbnails(self, _urls, _after):
            pass

    dialog = collection_panel.ArchivePickerDialog(FakePanel(), exclude={1})
    assert requests == [(1, 30, False)]  # only your own archives, a full page at a time
    dialog.show()
    qtbot.waitUntil(lambda: len(requests) == 2)  # the short list does not fill the view
    assert [row.archive.title for row in dialog._rows] == ["二", "三"]
    assert dialog.status.text() == "已加载 3 / 3 个稿件"

    dialog._rows[1].check.setChecked(True)
    dialog._rows[0].check.setChecked(True)
    assert dialog.chosen() == [(3, "三"), (2, "二")]
    qtbot.wait(20)
    assert len(requests) == 2  # nothing more to ask for
    dialog.search_edit.setText("BV3")
    dialog.search_edit.searchButton.click()
    assert len(dialog._rows) == 1 and dialog._rows[0].check.isChecked()
    assert dialog.chosen() == [(3, "三"), (2, "二")]
    dialog._rows[0].check.setChecked(False)
    dialog.search_edit.clear()
    qtbot.waitUntil(lambda: len(dialog._rows) == 2)
    assert [row.check.isChecked() for row in dialog._rows] == [True, False]
    assert dialog.chosen() == [(2, "二")]
    dialog.reject()
    dialog.deleteLater()


def test_publish_account_is_kept_apart_from_step_1(page, tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.presets import (
        ACCOUNT_SOURCE_DOWNLOAD,
        ACCOUNT_SOURCE_OWN,
        PublishPreferences,
    )
    from krok_helper.video_download.cookie_manager import CookieManager

    widget, calls = page
    download = CookieManager(str(tmp_path / "download.txt"))
    own = CookieManager(str(tmp_path / "publish.txt"))
    monkeypatch.setattr(widget._host, "bilibili_cookie_manager", lambda: download, raising=False)
    widget._own_cookies = own
    # Settings written before step 7 had its own account keep using step 1's.
    assert PublishPreferences.from_dict({}).account_source == ACCOUNT_SOURCE_DOWNLOAD
    assert PublishPreferences.from_dict({"account_source": "x"}).account_source == ACCOUNT_SOURCE_DOWNLOAD
    assert PublishPreferences.from_dict({"account_source": "own"}).to_dict()["account_source"] == ACCOUNT_SOURCE_OWN
    assert widget._cookie_manager() is download

    video = tmp_path / "a.mp4"
    video.write_bytes(b"\0" * 10)
    widget.add_videos([video])
    widget._on_metadata_loaded(_metadata())
    upload = widget._uploads[0]
    widget._on_upload_done(upload, VideoPart("n_a", "a"))
    assert widget._parts[0].uploaded is not None
    calls.clear()

    widget._choose_account_source(ACCOUNT_SOURCE_OWN)

    assert widget._prefs.account_source == ACCOUNT_SOURCE_OWN
    assert widget._cookie_manager() is own
    assert widget._metadata is None
    # The video was uploaded with step 1's account: it goes up again with the new one.
    assert widget._parts[0].uploaded is None and widget._uploads[0] is not upload
    assert widget._uploads[0].status == "queued"
    # No cookies of its own yet: the chip asks for a QR sign-in instead of reading over the network.
    assert not [call for call in calls if call[0] == "run"]
    assert widget.login_button.text() == "扫码登录"
    assert widget.account_status.text() == "扫码登录后即可投稿"

    widget._choose_account_source(ACCOUNT_SOURCE_DOWNLOAD)
    assert widget.login_button.text() == "去第 1 步登录"
    assert widget.account_status.text() == "第 1 步尚未登录 B 站"


def test_publish_account_cannot_switch_mid_submission(page, monkeypatch) -> None:
    from krok_helper.bilibili_publish.presets import ACCOUNT_SOURCE_DOWNLOAD, ACCOUNT_SOURCE_OWN

    widget, _calls = page
    infos: list[str] = []
    monkeypatch.setattr(page_module, "show_fluent_info", lambda _parent, text, **_kw: infos.append(text))
    widget._submit_waiting = True

    widget._choose_account_source(ACCOUNT_SOURCE_OWN)

    assert widget._prefs.account_source == ACCOUNT_SOURCE_DOWNLOAD
    assert infos


def test_account_menu_offers_both_accounts(page, tmp_path) -> None:
    from krok_helper.video_download.cookie_manager import CookieManager

    widget, _calls = page
    widget._own_cookies = CookieManager(str(tmp_path / "publish.txt"))
    menu = widget._build_account_menu()
    actions = [action for action in menu.actions() if not action.isSeparator()]
    texts = [action.text() for action in actions]
    assert texts == ["使用投稿专用账号", "使用第 1 步下载账号", "扫码登录投稿账号…", "退出投稿账号"]
    assert actions[1].isChecked() and not actions[0].isChecked()
    assert not actions[3].isEnabled()  # nothing to sign out of yet
    menu.deleteLater()


def test_login_dialog_saves_the_upload_account_only_from_its_current_round(page, tmp_path, monkeypatch) -> None:
    from PyQt6.QtCore import QObject, pyqtSignal

    from krok_helper.bilibili_publish.account import PublishLoginDialog, publish_cookie_path
    from krok_helper.video_download import video_download_page
    from krok_helper.video_download.bilibili_auth import BilibiliQrLoginService, QrLoginStatus, QrLoginTicket

    widget, _calls = page
    workers: list = []

    class Worker(QObject):
        resultReady = pyqtSignal(object)

        def __init__(self, cookie_manager, parent) -> None:
            super().__init__(parent)
            self.cookie_manager = cookie_manager
            self.stopped = False
            workers.append(self)

        def start(self) -> None:
            pass

        def stop(self) -> None:
            self.stopped = True

    saved: list = []

    class Service(BilibiliQrLoginService):
        def __init__(self) -> None:
            pass

        def save_login_cookies(self):
            saved.append(True)
            return tmp_path / "publish.txt"

    monkeypatch.setattr(video_download_page, "BilibiliQrLoginWorker", Worker)
    own = object()
    dialog = PublishLoginDialog(widget, own)
    first = workers[0]
    assert first.cookie_manager is own
    first.resultReady.emit(QrLoginTicket("https://x", "k", b""))
    QApplication.processEvents()
    assert dialog.status_label.text() == "请使用哔哩哔哩 App 扫码"
    first.resultReady.emit(QrLoginStatus(86090, ""))
    QApplication.processEvents()
    assert dialog.status_label.text() == "已扫码，请在手机上确认登录"

    dialog.refresh_button.click()
    assert first.stopped and len(workers) == 2
    first.resultReady.emit(Service())  # a stale round must not sign anyone in
    QApplication.processEvents()
    assert not saved
    workers[1].resultReady.emit(Service())
    QApplication.processEvents()
    assert saved and dialog.result() == dialog.DialogCode.Accepted
    dialog.deleteLater()
    assert publish_cookie_path().parent.name == "bilibili_publish"


def test_step_1_account_change_reloads_only_a_shared_account(page, tmp_path, monkeypatch) -> None:
    from krok_helper.bilibili_publish.presets import ACCOUNT_SOURCE_OWN

    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    loads: list[bool] = []
    monkeypatch.setattr(widget, "_load_metadata", lambda **_kw: loads.append(True))
    monkeypatch.setattr(widget, "isVisible", lambda: True)

    widget._prefs.account_source = ACCOUNT_SOURCE_OWN
    widget.on_download_account_changed()
    assert widget._metadata is not None and not loads  # its own account is not step 1's

    widget._prefs.account_source = page_module.ACCOUNT_SOURCE_DOWNLOAD
    widget.on_download_account_changed()
    assert widget._metadata is None and loads == [True]


def test_step_1_account_change_waits_for_the_running_submission(page, monkeypatch) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    monkeypatch.setattr(widget, "isVisible", lambda: False)
    widget._submit_waiting = True

    widget.on_download_account_changed()
    assert widget._metadata is not None and widget._download_account_pending

    widget._submit_waiting = False
    widget._set_busy(False)
    QApplication.processEvents()
    assert widget._metadata is None and not widget._download_account_pending


def _edit_two_parts(widget) -> None:
    widget._on_metadata_loaded(_metadata())
    widget._enter_edit_mode("BV1xx", ArchiveDraft(
        title="旧", tid=31, tags=["a"], aid=1,
        videos=[VideoPart("n1", "第一P", cid=11), VideoPart("n2", "第二P", cid=12)]), b"")


def test_replacing_a_submitted_part_keeps_its_place_and_title(page, tmp_path, monkeypatch) -> None:
    widget, calls = page
    _edit_two_parts(widget)
    asked = []
    monkeypatch.setattr(page_module, "ask_fluent_confirm", lambda _parent, text, **_kw: asked.append(text) or True)
    video = tmp_path / "新成片.mp4"
    video.write_bytes(b"v")
    calls.clear()

    widget._part_rows[1].replaceRequested.disconnect()  # the file dialog is not under test here
    assert widget._replace_part(1, video)

    assert not asked  # selecting a replacement starts uploading without confirmation
    first, second = widget._parts
    assert first.existing.cid == 11
    assert (second.title, second.path, second.existing, second.replaces.cid) == ("第二P", video, None, 12)
    assert [call for call in calls if call[0] == "run"]  # the new file starts uploading at once
    assert widget._part_rows[1].restore_button.isVisibleTo(widget._part_rows[1])
    assert not widget._part_rows[0].restore_button.isVisibleTo(widget._part_rows[0])
    assert "将替换原视频" in widget._part_rows[1].detail_label.text()
    parts = widget._build_plan().parts
    assert [part.existing.cid if part.existing else None for part in parts] == [11, None]

    widget._part_rows[1].restoreRequested.emit()
    restored = widget._parts[1]
    assert (restored.title, restored.path, restored.existing.cid) == ("第二P", None, 12)
    assert not widget._uploads  # the replacement's upload was dropped


def test_replacing_a_local_file_needs_no_confirmation(page, tmp_path, monkeypatch) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    monkeypatch.setattr(page_module, "ask_fluent_confirm", lambda *_a, **_kw: pytest.fail("asked"))
    shown = []
    monkeypatch.setattr(page_module, "show_fluent_info", lambda _parent, text: shown.append(text))
    old, other, new = (tmp_path / f"{name}.mp4" for name in ("初版", "伴奏", "终版"))
    for path in (old, other, new):
        path.write_bytes(b"v")
    widget._append_videos([old, other])
    widget._parts[1].title = "伴奏版"

    assert not widget._replace_part(0, other) and shown  # already a part of this submission
    assert widget._replace_part(0, new) and widget._replace_part(1, old)
    assert [(part.title, part.path, part.replaces) for part in widget._parts] == [
        ("终版", new, None), ("伴奏版", old, None)]  # a title that was the file name follows the file


def test_replace_button_asks_for_a_video_file(page, tmp_path, monkeypatch) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    old, new = tmp_path / "旧.mp4", tmp_path / "新.mp4"
    for path in (old, new):
        path.write_bytes(b"v")
    widget._append_videos([old])
    monkeypatch.setattr(page_module.QFileDialog, "getOpenFileName", lambda *_a, **_kw: (str(new), ""))

    widget._part_rows[0].replace_button.click()
    assert widget._parts[0].path == new


def _mime_for_paths(*paths: Path):
    from PyQt6.QtCore import QMimeData, QUrl

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    return mime


def _drag_enter(widget, *paths: Path):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtGui import QDragEnterEvent

    mime = _mime_for_paths(*paths)
    event = QDragEnterEvent(
        QPoint(10, 10),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    widget.event(event)
    return event


def _drag_leave(widget):
    from PyQt6.QtGui import QDragLeaveEvent

    event = QDragLeaveEvent()
    widget.event(event)
    return event


def _drop_files(widget, *paths: Path):
    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtGui import QDropEvent

    mime = _mime_for_paths(*paths)
    event = QDropEvent(
        QPointF(10, 10),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    widget.event(event)
    return event


def test_dropping_a_video_onto_a_submitted_part_replaces_it_in_place(page, tmp_path, monkeypatch) -> None:
    widget, calls = page
    _edit_two_parts(widget)
    asked = []
    monkeypatch.setattr(page_module, "ask_fluent_confirm", lambda _parent, text, **_kw: asked.append(text) or True)
    video = tmp_path / "拖入成片.mp4"
    video.write_bytes(b"v")
    calls.clear()

    row = widget._part_rows[1]
    assert row.acceptDrops() and not row.title_edit.acceptDrops()
    original_detail = row.detail_label.text()

    enter = _drag_enter(row, video)
    assert enter.isAccepted()
    assert "替换" in row.detail_label.text()

    _drag_leave(row)
    assert row.detail_label.text() == original_detail

    drop = _drop_files(row, video)
    assert drop.isAccepted()
    QApplication.processEvents()

    assert not asked
    first, second = widget._parts
    assert first.existing.cid == 11
    assert (second.title, second.path, second.existing, second.replaces.cid) == ("第二P", video, None, 12)
    assert [call for call in calls if call[0] == "run"]


def test_dropping_a_video_onto_a_local_part_replaces_it_without_confirmation(page, tmp_path, monkeypatch) -> None:
    widget, _calls = page
    widget._on_metadata_loaded(_metadata())
    monkeypatch.setattr(page_module, "ask_fluent_confirm", lambda *_a, **_kw: pytest.fail("asked"))
    old, new = tmp_path / "初版.mp4", tmp_path / "终版.mp4"
    for path in (old, new):
        path.write_bytes(b"v")
    widget._append_videos([old])

    drop = _drop_files(widget._part_rows[0], new)
    assert drop.isAccepted()
    QApplication.processEvents()

    assert (widget._parts[0].title, widget._parts[0].path) == ("终版", new)


def test_part_row_ignores_multiple_videos_non_videos_and_locked_drops(page, tmp_path) -> None:
    widget, _calls = page
    _edit_two_parts(widget)
    v1, v2, txt = tmp_path / "a.mp4", tmp_path / "b.mp4", tmp_path / "notes.txt"
    for path in (v1, v2, txt):
        path.write_bytes(b"x")
    row = widget._part_rows[0]

    assert not _drag_enter(row, v1, v2).isAccepted()
    assert not _drop_files(row, v1, v2).isAccepted()
    assert not _drag_enter(row, txt).isAccepted()
    assert not _drop_files(row, txt).isAccepted()

    row.set_editable(False)
    assert not _drag_enter(row, v1).isAccepted()
    assert not _drop_files(row, v1).isAccepted()
    QApplication.processEvents()
    assert widget._parts[0].existing.cid == 11 and widget._parts[0].path is None


def test_compose_cards_get_painted_shadows_instead_of_graphics_effects(page) -> None:
    """A drop-shadow effect re-rendered and re-blurred each card on every scroll step."""
    from PyQt6.QtCore import QPoint
    from PyQt6.QtGui import QImage, QRegion

    from krok_helper.bilibili_publish.widgets import CardShadowBody
    from krok_helper.ui_kit import CardWidget

    widget, _calls = page
    widget.resize(1400, 900)
    widget.show()
    QApplication.processEvents()
    body = widget._compose_scroll.widget()
    assert isinstance(body, CardShadowBody)
    cards = [card for card in body.findChildren(CardWidget) if card.parentWidget() is body]
    assert len(cards) == 5
    assert all(card.graphicsEffect() is None for card in cards)

    image = QImage(body.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    body.render(image, QPoint(), QRegion(), QWidget.RenderFlag(0))
    for card in cards:
        below = card.geometry().bottom() + 3
        assert image.pixelColor(card.geometry().center().x(), below).alpha() > 0


def test_cover_view_scales_the_image_once_at_device_pixels(page, monkeypatch) -> None:
    from PyQt6.QtCore import QBuffer, QSize
    from PyQt6.QtGui import QColor, QImage, QPixmap

    widget, _calls = page
    image = QImage(1920, 1080, QImage.Format.Format_RGB32)
    image.fill(QColor(90, 140, 200))
    buffer = QBuffer()
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    view = widget.cover_view
    view.set_image(bytes(buffer.data()))
    monkeypatch.setattr(view, "devicePixelRatioF", lambda: 1.5)
    scaled = []
    original = QPixmap.scaled

    def counting(self, *args, **kwargs):
        scaled.append(args[0] if args else None)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(QPixmap, "scaled", counting)
    for _ in range(3):
        view.grab()
    assert len(scaled) == 1
    pixmap = view._scaled[2]
    assert pixmap.devicePixelRatio() == 1.5
    assert pixmap.size() == QSize(474, 267)  # 318x178 inner rect at 1.5x, 16:9 kept

    view.set_image(bytes(buffer.data()))
    view.grab()
    assert len(scaled) == 2
