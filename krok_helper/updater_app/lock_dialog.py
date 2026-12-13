"""与主程序同风格的「目录被占用」恢复弹窗。

基于 qfluentwidgets ``MessageBox``(蒙层 + 圆角面板 + 阴影)——与 SUG 主程序
的 Fluent 对话框同一条实现路径，在用户机器上久经验证。

⚠ 历史教训：不要手搓 QWidget/QDialog + FramelessWindowHint +
WA_TranslucentBackground 的自绘弹窗——在部分 Windows 机器上无法渲染，恢复
Qt::Dialog 类型位后甚至会在 exec() 阶段触发 Qt 原生层 fail-fast（0xC0000409）。
主更新窗口那种写法仅对 QWidget 成立，对 QDialog 不成立。
"""

from __future__ import annotations

from concurrent.futures import Future
from threading import Event
from typing import Optional

from PyQt6.QtCore import QCoreApplication, QObject, pyqtSignal, pyqtSlot
from qfluentwidgets import MessageBox
from krok_helper.updater_app.language import ui_text

DEFAULT_INFORMATIVE_TEXT = (
    "结束正在使用的程序可能丢失其中未保存的内容"
    "（资源管理器结束后会自动重新启动）。\n"
    "系统进程与安全软件不会被更新器结束；如仍失败，请重启电脑后再次尝试更新。"
)


class LockRecoveryDialog(MessageBox):
    """占用进程恢复弹窗；点重试按钮后 :attr:`retry_requested` 为 True。"""

    def __init__(
        self,
        body_text: str,
        detail_text: str,
        retry_label: str,
        parent=None,
        informative_text: Optional[str] = None,
    ) -> None:
        if parent is None:
            # MaskDialogBase 按父窗口尺寸铺蒙层，没有 parent 无法工作
            raise ValueError("LockRecoveryDialog 必须提供 parent")
        if informative_text is None:
            informative_text = ui_text(DEFAULT_INFORMATIVE_TEXT)

        content = f"{body_text}\n{detail_text}\n{informative_text}"
        super().__init__(ui_text("更新文件替换受阻"), content, parent)

        self.retry_requested = False
        self.yesSignal.connect(self._mark_retry)
        self.yesButton.setText(retry_label)
        self.yesButton.adjustSize()
        self.cancelButton.setText(ui_text("关闭"))
        # 进程清单可选中复制，方便用户反馈
        self.setContentCopyable(True)

    def _mark_retry(self) -> None:
        self.retry_requested = True


class TargetRetryPrompt(QObject):
    """Pause only the update worker while the GUI offers a non-destructive retry."""

    requested = pyqtSignal(str, object, object)

    def __init__(self, window):
        super().__init__(window)
        self._closing = Event()
        QCoreApplication.instance().aboutToQuit.connect(self._closing.set)
        self.requested.connect(self._show)

    def ask(self, name, entries) -> bool:
        answer = Future()
        self.requested.emit(name, entries, answer)
        while not self._closing.is_set():
            try:
                return answer.result(timeout=0.25)
            except TimeoutError:
                continue
        return False

    @pyqtSlot(str, object, object)
    def _show(self, name, entries, answer):
        try:
            detail = "\n".join(ui_text("{name}（PID {pid}）", name=label, pid=pid)
                               for pid, label in entries[:4])
            dialog = LockRecoveryDialog(
                ui_text("暂时无法写入 {name}", name=name),
                detail,
                ui_text("重试"),
                parent=self.parent(),
                informative_text=ui_text(
                    "请保存工作并关闭占用文件的程序，或检查写入权限。重试将继续使用已下载的差分包。"
                ),
            )
            dialog.exec()
            answer.set_result(dialog.retry_requested)
        except Exception:
            answer.set_result(False)
