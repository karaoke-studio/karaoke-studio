from PyQt6.QtCore import Q_ARG, QMetaObject, Qt
from PyQt6.QtMultimedia import QMediaPlayer


class PreviewMediaPlayer(QMediaPlayer):
    def setPosition(self, position: int) -> None:
        # PyQt 6.11 直接跳转时持有 GIL。Qt 重连音频输出要等旧渲染器释放锁，
        # 而旧渲染器在 disconnectNotify 中又要获取 GIL。
        # invokeMethod 在调用期间释放 GIL，直接调用原生槽可保持跳转和播放的顺序。
        QMetaObject.invokeMethod(
            self,
            "setPosition",
            Qt.ConnectionType.DirectConnection,
            Q_ARG("qint64", position),
        )
