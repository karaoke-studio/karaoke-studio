"""通过实际角色和布局下拉框验证点击选择、拖动排序和长菜单滚动。"""

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QMouseEvent, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel


@pytest.fixture
def panel(qtbot):
    """让属性面板和它创建的弹出菜单走正常的 Qt 事件分发。"""
    widget = PropertyPanel()
    qtbot.addWidget(widget)
    widget.resize(640, 640)
    widget.show()
    widget.merge_roles(["主唱", "上移", "コーラス"])
    widget.set_current_scheme_key("custom:上移")
    return widget


def _open_menu(panel, *, layout=False):
    """从用户实际点击的组合框打开，不单独构造菜单。"""
    combo = panel._layout_combo if layout else panel._singer_combo
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    menu = combo.dropMenu
    assert menu is not None and menu.isVisible()
    return menu


def _row_point(view, row, *, after=False):
    """落在行上半部或下半部，避免在插入位置的分界像素上测试。"""
    rect = view.visualItemRect(view.item(row))
    offset = 3 * rect.height() // 4 if after else rect.height() // 4
    point = QPoint(rect.center().x(), rect.top() + offset)
    assert view.viewport().rect().contains(point)
    return point


def _held_move(viewport, pos):
    """显式携带按住的左键，离屏 Qt 平台也能复现拖动中的鼠标状态。"""
    event = QMouseEvent(
        QEvent.Type.MouseMove, QPointF(pos), QPointF(viewport.mapToGlobal(pos)),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(viewport, event)


def _drag(view, start, end):
    """从按下到释放都发送给真实菜单的视口。"""
    viewport = view.viewport()
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
    _held_move(viewport, end)
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=end)
    QApplication.processEvents()


def test_shortcuts_announce_each_real_change_once_without_editing_style(panel, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties import property_panel as pp

    panel.resize(880, 640)
    QApplication.processEvents()
    shortcuts = panel._role_targets.buttons
    assert [b.accessibleName() for b in shortcuts] == panel.role_names
    assert [b.isChecked() for b in shortcuts] == [False, True, False]
    notices, edits, selections = [], [], []
    monkeypatch.setattr(pp.InfoBar, "success", lambda **kw: notices.append(kw))
    panel.styleChanged.connect(edits.append)
    panel.schemeSelectionChanged.connect(selections.append)
    QTest.mouseClick(shortcuts[0], Qt.MouseButton.LeftButton)
    QTest.mouseClick(shortcuts[0], Qt.MouseButton.LeftButton)
    assert panel.current_scheme_key() == "custom:主唱"
    assert [b.isChecked() for b in shortcuts] == [True, False, False]
    assert selections == ["custom:主唱"]
    assert not edits
    assert [notice["content"] for notice in notices] == ["正在编辑「主唱」的样式"]
    panel.set_current_scheme_key("global")
    assert not any(b.isChecked() for b in shortcuts)


def test_shortcuts_use_spare_space_and_follow_live_color(panel):
    from PyQt6.QtGui import QColor

    panel.resize(880, 640)
    QApplication.processEvents()
    panel._update_current_fill(color="#39C5BB")
    assert panel._role_targets.buttons[1].property("swatch") == QColor("#39C5BB")
    panel.resize(480, 640)
    QApplication.processEvents()
    assert not panel._role_targets.buttons
    assert panel._singer_combo.currentText() == "上移"
    assert panel._role_navigation.rect().contains(panel._font_preview_button.geometry())
    panel.resize(880, 640)
    QApplication.processEvents()
    assert panel._role_targets.buttons[1].isChecked()
    assert panel._role_targets.buttons[1].property("swatch") == QColor("#39C5BB")


@pytest.mark.parametrize("width", [720, 865, 1200])
def test_twenty_roles_browse_select_and_edit_last_role(panel, width):
    from copy import deepcopy

    panel.resize(width, 640)
    panel.merge_roles([f"歌手 {i:02}" for i in range(4, 21)])
    panel.set_current_scheme_key("custom:主唱")
    strip = panel._role_targets
    edits, selections = [], []
    panel.styleChanged.connect(edits.append)
    panel.schemeSelectionChanged.connect(selections.append)
    QApplication.processEvents()
    assert strip.y() == panel._font_preview_button.y()
    assert [b.accessibleName() for b in strip.buttons] == panel.role_names
    assert 0 < strip.viewport.width() < strip.track.width()

    def wheel(delta):
        button = strip.buttons[0]
        pos = button.rect().center()
        QApplication.sendEvent(button, QWheelEvent(
            QPointF(pos), QPointF(button.mapToGlobal(pos)), QPoint(), QPoint(0, delta),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate, False,
        ))
    wheel(-120)
    assert strip.track.x() < 0
    wheel(120)
    assert strip.track.x() == 0
    for _ in range(30):
        wheel(-120)
    assert strip.track.x() + strip.track.width() == strip.viewport.width()
    assert not edits and not selections
    assert panel.current_scheme_key() == "custom:主唱"
    before = deepcopy(panel.subtitle_style.custom_style_schemes)
    QTest.mouseClick(strip.buttons[-1], Qt.MouseButton.LeftButton)
    assert selections == ["custom:歌手 20"]
    assert strip.buttons[-1].isChecked()
    panel._update_current_fill(color="#39C5BB")
    after = panel.subtitle_style.custom_style_schemes
    assert [key for key in after if before[key] != after[key]] == ["歌手 20"]
    panel._singer_combo.setCurrentIndex(2)
    assert strip.buttons[0].isChecked() and strip.track.x() == 0
    panel._singer_combo.setCurrentIndex(21)
    assert strip.buttons[-1].isChecked() and strip.track.geometry().right() == strip.viewport.rect().right()
    panel.apply_role_order(list(reversed(panel.role_names)))
    assert strip.buttons[0].accessibleName() == "歌手 20"
    assert strip.buttons[0].isChecked()


def test_shortcuts_keep_role_keys_after_rename_and_delete(panel, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties import property_panel as pp

    panel.resize(900, 640)
    name = "A & B"
    monkeypatch.setattr(pp, "fluent_get_text", lambda *args, **kwargs: (name, True))
    panel._rename_current_role()
    shortcuts = panel._role_targets.buttons
    assert [b.accessibleName() for b in shortcuts] == ["主唱", name, "コーラス"]
    assert shortcuts[1].isChecked()
    panel.set_current_scheme_key("global")
    shortcuts[1].click()
    assert panel.current_scheme_key() == "custom:A & B"
    monkeypatch.setattr(panel, "_confirm_role_deletion", lambda _: "")
    panel._delete_current_role()
    assert [b.accessibleName() for b in shortcuts] == ["主唱", "コーラス"]
    assert not any(b.isChecked() for b in shortcuts)
    shortcuts[1].click()
    assert panel.current_scheme_key() == "custom:コーラス"


def test_drop_reorders_open_menu_without_selecting_then_click_uses_new_row(panel):
    """把第一位角色拖到末尾，再点同一菜单中的新末行，检查点击绑定。"""
    combo = panel._singer_combo
    menu = _open_menu(panel)
    view = menu.view
    orders, selections = [], []
    panel.roleOrderChanged.connect(orders.append)
    panel.schemeSelectionChanged.connect(selections.append)
    _drag(view, _row_point(view, 2), _row_point(view, 4, after=True))

    assert orders == [["上移", "コーラス", "主唱"]]
    assert panel.role_names == orders[0]
    assert [combo.itemData(i) for i in range(combo.count())] == [
        "global", "custom:标题", "custom:上移", "custom:コーラス", "custom:主唱",
    ]
    assert panel.current_scheme_key() == "custom:上移" and not selections
    shortcuts = panel._role_targets.buttons
    assert [b.accessibleName() for b in shortcuts] == orders[0][:len(shortcuts)]
    assert shortcuts[0].isChecked()
    assert menu.isVisible()
    assert [view.item(i).text().strip() for i in range(2, view.count())] == orders[0]
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=_row_point(view, 4))
    assert panel.current_scheme_key() == "custom:主唱"
    assert len(orders) == 1


@pytest.mark.parametrize(("source", "target"), [(0, 4), (1, 3), (4, 0)])
def test_builtin_rows_cannot_be_dragged_or_used_as_drop_targets(panel, source, target):
    """内置行作为起点或落点时，固定次序和已选角色都保留。"""
    view = _open_menu(panel).view
    orders = []
    panel.roleOrderChanged.connect(orders.append)
    _drag(view, _row_point(view, source), _row_point(view, target))
    assert not orders
    assert panel.role_names == ["主唱", "上移", "コーラス"]
    assert panel.current_scheme_key() == "custom:上移"


def test_escape_cancels_role_drag_before_mouse_release(panel):
    """角色移动到有效插入位置后，Esc 可以撤销尚未松手的操作。"""
    menu = _open_menu(panel)
    view = menu.view
    viewport = view.viewport()
    orders = []
    panel.roleOrderChanged.connect(orders.append)
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=_row_point(view, 4))
    _held_move(viewport, _row_point(view, 2))
    QTest.keyClick(view, Qt.Key.Key_Escape)
    # Esc 可关闭菜单，把随后真实发生的松手交给仍存在的父窗口。
    QTest.mouseRelease(panel, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
    QApplication.processEvents()
    assert not orders and panel.role_names == ["主唱", "上移", "コーラス"]
    assert panel.current_scheme_key() == "custom:上移"


def test_switching_project_closes_drag_without_applying_old_role_names(panel):
    """两个工程可以使用同名角色；切工程时取消进行中的拖动。"""
    menu = _open_menu(panel)
    viewport = menu.view.viewport()
    orders = []
    panel.roleOrderChanged.connect(orders.append)
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=_row_point(menu.view, 4))
    _held_move(viewport, _row_point(menu.view, 2))
    panel.set_project_generation(panel._project_generation + 1)
    assert not menu.isVisible() and panel._singer_combo.dropMenu is None
    QTest.mouseRelease(panel, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
    assert not orders and panel.role_names == ["主唱", "上移", "コーラス"]


def test_keyboard_selects_role_after_reordering_in_same_popup(panel):
    """菜单行移动后，方向键和回车也按新的可见行选择角色。"""
    menu = _open_menu(panel)
    _drag(menu.view, _row_point(menu.view, 2), _row_point(menu.view, 4, after=True))
    QTest.keyClick(menu.view, Qt.Key.Key_Down)
    QTest.keyClick(menu.view, Qt.Key.Key_Return)
    assert panel.current_scheme_key() == "custom:コーラス"


def test_drag_near_bottom_scrolls_to_roles_below_initial_view(panel, qtbot):
    """按住首个角色停在菜单底边，可将它移到最初未显示的位置。"""
    panel.merge_roles([f"追加角色 {n}" for n in range(15)])
    panel._singer_combo.setMaxVisibleItems(6)
    view = _open_menu(panel).view
    viewport = view.viewport()
    view.scrollToTop()
    scrollbar = view.verticalScrollBar()
    assert scrollbar.maximum() > 0
    visible_bottom = QPoint(viewport.rect().center().x(), viewport.height() - 4)
    initial_last_row = view.indexAt(visible_bottom).row()
    assert initial_last_row > 2
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=_row_point(view, 2))
    _held_move(viewport, visible_bottom)
    qtbot.waitUntil(lambda: view.indexAt(visible_bottom).row() >= initial_last_row + 2, timeout=3000)
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=visible_bottom)
    assert panel.role_names.index("主唱") > initial_last_row - 2
    assert panel.current_scheme_key() == "custom:上移"


def test_two_menu_drags_save_and_reopen_with_same_lyrics(qapp, monkeypatch, tmp_path):
    """同一个菜单连续向上拖两次，真实写盘并用另一个窗口打开工程。"""
    from tests.test_subtitle_render_project_store import _make_window, _write_demo_lrc

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    path = tmp_path / "角色顺序.yurika"
    win = _make_window(qapp, monkeypatch)
    try:
        lrc = _write_demo_lrc(
            tmp_path / "roles.lrc",
            "【主唱】[00:01:00]甲[00:02:00]\n【和声】[00:03:00]乙[00:04:00]\n",
        )
        assert win.load_from_lrc(lrc) is not None
        prop = win._property_panel
        prop._add_custom_scheme("备用")
        prop.set_current_scheme_key("custom:和声")
        labels = [[ch.role_label for ch in line.chars] for line in win._timing_track.lines]
        assert win._timing_track.role_options == ["主唱", "和声"]
        win._set_project_dirty(False)
        win.show()
        menu = _open_menu(prop)
        view = menu.view
        _drag(view, _row_point(view, 4), _row_point(view, 2))
        assert prop.role_names == ["备用", "主唱", "和声"]
        _drag(view, _row_point(view, 4), _row_point(view, 3))
        order = ["备用", "和声", "主唱"]
        assert prop.role_names == win._lyrics_panel._role_options == order
        assert win.has_unsaved_changes() and prop.current_scheme_key() == "custom:和声"
        menu.close()
        assert win._write_project(path) and path.is_file()
    finally:
        win.discard_unsaved()
        win.close()

    restored = _make_window(qapp, monkeypatch)
    try:
        assert restored._open_project_path(path, confirm_discard=False)
        restored.show()
        prop = restored._property_panel
        menu = _open_menu(prop)
        assert [menu.view.item(row).text().strip() for row in range(2, menu.view.count())] == order
        assert restored._lyrics_panel._role_options == order
        assert prop.current_scheme_key() == "custom:和声"
        assert [[ch.role_label for ch in line.chars] for line in restored._timing_track.lines] == labels
        assert not restored.has_unsaved_changes()
        menu.close()
    finally:
        restored.discard_unsaved()
        restored.close()


def test_layout_drag_keeps_selection_references_and_original_edit_target(panel, monkeypatch):
    from krok_helper.subtitle_render.domain.models import LyricsLayout, Style, TitleOverlay
    from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index
    from krok_helper.subtitle_render.frontend.properties.property_panel import retranslate_properties
    from tests.test_subtitle_property_localization import _use_catalog

    layouts = [LyricsLayout(name=name, layout_id=key, line_gap_px=gap)
               for name, key, gap in [("上移", "a", 51), ("B", "b", 52), ("C", "c", 53)]]
    panel.set_style(Style(layouts=layouts, title_overlays=[TitleOverlay(layout_index=3)]))
    original = list(panel.subtitle_style.layouts)
    builtin_ids = [layout.layout_id for layout in original[3:]]
    panel.setCurrentIndex(property_page_index("layout"))
    panel.select_layout_index(2)
    panel.set_layout_order(("a", "hidden", "b", "c"))
    combo = panel._layout_combo
    title = panel._title_cards[0].layout_combo
    edits, orders = [], []
    panel.styleChanged.connect(edits.append)
    panel.layoutOrderChanged.connect(orders.append)
    view = _open_menu(panel, layout=True).view
    _drag(view, _row_point(view, 0), _row_point(view, 2))
    _drag(view, _row_point(view, 2), _row_point(view, 0))
    assert not orders
    _drag(view, _row_point(view, 1), _row_point(view, 3, after=True))
    _drag(view, _row_point(view, 2), _row_point(view, 1))
    assert orders == [
        ["b", "hidden", "c", "a", *builtin_ids],
        ["c", "hidden", "b", "a", *builtin_ids],
    ]
    assert panel.current_layout_index() == 2 and panel._line_gap_spin.value() == 52
    assert title.currentData() == 3
    assert [title.itemData(row) for row in range(4)] == [0, 3, 2, 1]
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=_row_point(view, 3))
    for language, hint in [("en_US", "Drag layouts"), ("ja_JP", "ドラッグ"), ("zh_CN", "拖动布局")]:
        _use_catalog(monkeypatch, language)
        retranslate_properties(panel)
        assert hint in combo.toolTip()
        assert [combo.itemData(row) for row in range(4)] == [0, 3, 2, 1]
        assert combo.currentText() == "上移" and panel.current_layout_index() == 1
        assert panel._line_gap_spin.value() == 51
    assert not edits and panel.subtitle_style.layouts == original
    panel._line_gap_spin.setValue(61)
    assert [layout.line_gap_px for layout in panel.subtitle_style.layouts[:3]] == [61, 52, 53]


def test_layout_drag_is_global_without_saving_the_project(qapp, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index
    from tests.test_subtitle_render_project_store import _make_window, _write_demo_lrc

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    path = tmp_path / "before.yurika"
    win = _make_window(qapp, monkeypatch)
    try:
        lrc = _write_demo_lrc(tmp_path / "lyrics.lrc", "[00:01:00]甲[00:02:00]\n[00:03:00]乙[00:04:00]\n")
        assert win.load_from_lrc(lrc) is not None
        assert win._write_project(path)
        win.show()
        prop = win._property_panel
        prop.setCurrentIndex(property_page_index("layout"))
        original = [layout.layout_id for layout in win._style.layouts]
        refs = [line.layout_index for line in win._timing_track.lines]
        view = _open_menu(prop, layout=True).view
        _drag(view, _row_point(view, 3), _row_point(view, 1))
        prop._layout_combo.dropMenu.close()
        assert [index for index, _ in win._lyrics_panel._layout_choices()][:4] == [0, 3, 1, 2]
        assert [layout.layout_id for layout in win._style.layouts] == original
        assert [line.layout_index for line in win._timing_track.lines] == refs
        assert not win.has_unsaved_changes()
    finally:
        win.discard_unsaved()
        win.close()

    restored = _make_window(qapp, monkeypatch)
    try:
        expected = [original[2], original[0], original[1], *original[3:]]

        def visible_ids():
            combo = restored._property_panel._layout_combo
            return [restored._style.layouts[combo.itemData(i) - 1].layout_id
                    for i in range(1, combo.count())]

        assert visible_ids() == expected
        assert restored._open_project_path(path, confirm_discard=False)
        assert visible_ids() == expected
        assert [line.layout_index for line in restored._timing_track.lines] == refs
        assert not restored.has_unsaved_changes()
    finally:
        restored.discard_unsaved()
        restored.close()
