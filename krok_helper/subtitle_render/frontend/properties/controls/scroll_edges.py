"""滚动区上下边缘的补画。

主窗口里装各步骤页面的容器是原生子窗口。显示缩放不是整数倍（125%、150%）时，Qt 把容器的位置和
要更新的范围分别取整成物理像素，合起来可能比实际少一行，滚动区最边上的一行就留着旧画面。
更新范围多带上外面的边框，少掉的就只是没有变化的边框。
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect
from PyQt6.QtWidgets import QAbstractScrollArea, QWidget

_STRIP = 3


class ScrollEdgeRepaint(QObject):
    """内容画到了滚动区的上下边缘时，连同 ``frame`` 的边框再补画一窄条。"""

    def __init__(self, area: QAbstractScrollArea, frame: QWidget) -> None:
        super().__init__(area)
        self._viewport = area.viewport()
        self._frame = frame
        self._viewport.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Paint:
            region = event.region()
            width, height = watched.width(), watched.height()
            # 只画了边缘这几行的就是补画本身，不再接着补。
            if region.intersects(QRect(0, _STRIP, width, height - 2 * _STRIP)):
                origin = watched.mapTo(self._frame, QPoint(0, 0))
                for edge, top in ((0, -_STRIP), (height - 1, height - _STRIP)):
                    if region.intersects(QRect(0, edge, width, 1)):
                        self._frame.update(QRect(origin.x(), origin.y() + top, width, 2 * _STRIP))
        return False


__all__ = ["ScrollEdgeRepaint"]
