"""通过实际角色下拉框验证点击选择、拖动排序和长菜单滚动。"""

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QMouseEvent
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


def _open_menu(panel):
    """从用户实际点击的组合框打开，不单独构造菜单。"""
    combo = panel._singer_combo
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
