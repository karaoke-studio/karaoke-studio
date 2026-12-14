"""在角色和布局选择菜单中拖动行，松开后由属性面板保存顺序。"""

from PyQt6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, pyqtSignal as Signal
from PyQt6.QtWidgets import QApplication, QFrame, QListWidget, QWidget
from qfluentwidgets import themeColor
from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu

from krok_helper.subtitle_render.frontend.properties.controls.inputs import WheelFocusedComboBox


class OrderableComboBox(WheelFocusedComboBox):
    """按 itemData 排序，前 fixed_rows 项固定。"""

    menuAboutToShow = Signal()
    orderRequested = Signal(list)

    def __init__(self, parent=None, *, fixed_rows=1):
        super().__init__(parent)
        self.fixed_rows = fixed_rows

    def _createComboMenu(self):
        self.menuAboutToShow.emit()
        # Fluent 的 action 回调捕获建菜单时的下标，排序后按当时的键定位同一项。
        self._menu_keys = [self.itemData(i) for i in range(self.count())]
        return _OrderMenu(self)

    def _onItemClicked(self, index):  # noqa: N802
        current = self.findData(self._menu_keys[index])
        if current >= 0:
            super()._onItemClicked(current)

    def close_stale_menu(self):
        """外部增删或切工程时关闭旧列表；本次拖动引起的回显可以原地更新。"""
        menu = self.dropMenu
        if menu is not None and not menu.committing_order:
            self._closeComboMenu()


class _OrderMenu(ComboBoxMenu):
    """普通点击选择，超过系统拖动距离才进入排序。"""

    def __init__(self, combo):
        super().__init__(combo)
        self._combo = combo
        self.committing_order = False
        self._pressed_row = -1
        self._dragging = False
        self._position = QPoint()
        self._press_position = QPoint()
        self.view.setIconSize(QSize(24, 24))
        viewport = self.view.viewport()
        self._line = QFrame(viewport)
        self._line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._line.hide()
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(35)
        self._scroll_timer.timeout.connect(self._scroll_at_edge)
        viewport.installEventFilter(self)
        self.view.installEventFilter(self)

    def _createItemIcon(self, action):  # noqa: N802
        """直接交给角色图标引擎按屏幕倍率绘制，保留原有两层颜色。"""
        return action.icon()

    def addAction(self, action):  # noqa: N802
        # 业务键随 QAction 移动；日文显示名或同名文案都不影响排序。
        action.setData(self._combo.itemData(self.view.count()))
        super().addAction(action)

    def _insertion_boundary(self):
        """上半行表示插在它前面，下半行表示插在它后面；固定行和菜单外不能落下。"""
        viewport = self.view.viewport()
        if not viewport.rect().contains(self._position):
            return None
        item = self.view.itemAt(self._position)
        if item is None:
            last = self.view.item(self.view.count() - 1)
            if last and self._position.y() > self.view.visualItemRect(last).bottom():
                return self.view.count()
            return None
        row = self.view.row(item)
        if row < self._combo.fixed_rows:
            return None
        return row + int(self._position.y() > self.view.visualItemRect(item).center().y())

    def _update_line(self):
        boundary = self._insertion_boundary()
        if self._pressed_row < self._combo.fixed_rows or boundary is None:
            self._line.hide()
            return
        viewport = self.view.viewport()
        if boundary < self.view.count():
            y = self.view.visualItemRect(self.view.item(boundary)).top()
        else:
            y = self.view.visualItemRect(self.view.item(boundary - 1)).bottom() + 1
        self._line.setGeometry(8, max(0, min(y - 1, viewport.height() - 2)),
                               max(0, viewport.width() - 16), 2)
        self._line.show()
        self._line.raise_()

    def _scroll_at_edge(self):
        """按住靠近上下边缘时持续滚动，长菜单可以跨越当前可见范围。"""
        viewport = self.view.viewport()
        if not viewport.rect().contains(self._position):
            return
        y = self._position.y()
        step = max(1, self.itemHeight // 3)
        if y < 18:
            step = -step
        elif y < viewport.height() - 18:
            return
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.value() + step)
        self._update_line()

    def _move_item(self, source, boundary):
        """面板接受新顺序后，原地移动菜单行和对应动作，保留选中项及滚动位置。"""
        if source < self._combo.fixed_rows or boundary is None or boundary in (source, source + 1):
            return
        target = boundary - int(boundary > source)
        keys = [action.data() for action in self.menuActions()]
        if keys != self._combo_keys():
            self.close()
            return
        keys.insert(target, keys.pop(source))
        self.committing_order = True
        try:
            self._combo.orderRequested.emit(keys[self._combo.fixed_rows:])
        finally:
            self.committing_order = False
        if keys != self._combo_keys():
            self.close()
            return

        # 绕过 Fluent takeItem/insertItem 的整窗尺寸重算；移动不改变总行高与最大宽度。
        scroll = self.view.verticalScrollBar().value()
        selected = self.view.currentItem()
        item = QListWidget.takeItem(self.view, source)
        QListWidget.insertItem(self.view, target, item)
        if selected is not None:
            self.view.setCurrentItem(selected)
        self.view.verticalScrollBar().setValue(scroll)
        actions = self.menuActions()
        action = actions.pop(source)
        before = actions[target] if target < len(actions) else None
        actions.insert(target, action)
        QWidget.insertAction(self, before, action)

    def _combo_keys(self):
        """核对当前工程的清单，防止弹出期间外部改动造成错位。"""
        return [self._combo.itemData(i) for i in range(self._combo.count())]

    def _reset_gesture(self):
        self._pressed_row = -1
        self._dragging = False
        self._scroll_timer.stop()
        self._line.hide()

    def hideEvent(self, event):  # noqa: N802
        """停止拖动和入场动画，快速点击或按 Esc 时不能再访问已关闭的菜单。"""
        self._reset_gesture()
        if self.aniManager is not None:
            position = self.aniManager.ani
            (position.group() or position).stop()
        super().hideEvent(event)

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.view and event.type() == QEvent.Type.KeyPress:
            if self._handle_key(event.key()):
                return True
        if watched is self.view.viewport():
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._press_position = event.position().toPoint()
                self._pressed_row = self.view.indexAt(self._press_position).row()
                self._dragging = False
                return self._pressed_row >= 0
            if kind == QEvent.Type.MouseMove and self._pressed_row >= 0:
                self._position = event.position().toPoint()
                if not self._dragging and (self._position - self._press_position).manhattanLength() >= QApplication.startDragDistance():
                    self._dragging = True
                    if self._pressed_row >= self._combo.fixed_rows:
                        self._line.setStyleSheet(f"background: {themeColor().name()};")
                        self._scroll_timer.start()
                if self._dragging:
                    self._update_line()
                return True
            if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton and self._pressed_row >= 0:
                self._position = event.position().toPoint()
                source, dragging = self._pressed_row, self._dragging
                boundary = self._insertion_boundary()
                self._reset_gesture()
                if dragging:
                    self._move_item(source, boundary)
                elif self.view.indexAt(self._position).row() == source:
                    self._onItemClicked(self.view.item(source))
                return True
        return super().eventFilter(watched, event)

    def _handle_key(self, key):
        """弹层或其列表收到键盘焦点时都能取消，或用方向键和回车选择。"""
        if key == Qt.Key.Key_Escape:
            self._reset_gesture()
            self.close()
            return True
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            delta = -1 if key == Qt.Key.Key_Up else 1
            self.view.setCurrentRow(max(0, min(self.view.count() - 1, self.view.currentRow() + delta)))
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if self.view.currentItem() is not None:
                self._onItemClicked(self.view.currentItem())
            return True
        return False

    def keyPressEvent(self, event):  # noqa: N802
        if not self._handle_key(event.key()):
            super().keyPressEvent(event)
