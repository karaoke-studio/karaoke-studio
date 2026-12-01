"""Localized presentation of the render workspace's commands and project state."""

from PyQt6.QtCore import Qt
from qfluentwidgets import StateToolTip

from krok_helper.localization import LocalizedText, localized_processing_message, tr
from krok_helper.messages import SourceMessage


def render_text(source: str, /, **fields) -> LocalizedText:
    return LocalizedText("RenderWindow", source, **{
        name: localized_processing_message(value) if isinstance(value, BaseException) else value
        for name, value in fields.items()
    })


def show_status(label, message: str) -> None:
    """Keep UI-owned messages refreshable and external tool output verbatim."""
    if isinstance(message, SourceMessage):
        message = message.format_with(render_text)
    label._render_status_message = message
    label.setText(message.render() if isinstance(message, LocalizedText) else message)


def progress_text(message: str, percent: int) -> LocalizedText:
    if isinstance(message, SourceMessage):
        message = message.format_with(render_text)
    elif not isinstance(message, LocalizedText):
        message = render_text(message)
    return render_text("{message} {percent}%", message=message, percent=percent)


class RenderProgressTip(StateToolTip):
    """Keep the full progress message available as the active language changes."""

    def _fit_text(self, label, message: str) -> None:
        text = message.render() if isinstance(message, LocalizedText) else message
        width = max(1, self.closeButton.x() - label.x() - 4)
        shown = label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, width)
        label.setText(shown)
        label.adjustSize()
        label.setToolTip(text if shown != text else "")
        label.setAccessibleName(text)

    def retranslate_ui(self) -> None:
        self._fit_text(self.titleLabel, self.title)
        self._fit_text(self.contentLabel, self.content)

    def setContent(self, content: str) -> None:
        self.content = content
        self._fit_text(self.contentLabel, content)


def file_filter(source: str) -> str:
    """Translate file type descriptions at dialog-open time, preserving their patterns."""
    groups = []
    for group in source.split(";;"):
        description, separator, patterns = group.rpartition(" (")
        groups.append(render_text(description) + separator + patterns if separator else group)
    return ";;".join(groups)


def project_status_text(state) -> str:
    parts = [state.display_name if state.path else tr("Workflow", "未命名项目")]
    if state.saving:
        parts.append(tr("Workflow", "正在保存"))
    elif state.save_error:
        parts.append(tr("Workflow", "保存失败"))
    elif state.dirty:
        parts.append(tr("Workflow", "未保存"))
    if state.exporting:
        parts.append(tr("Workflow", "导出中"))
    if state.missing_resources:
        parts.append(tr("Workflow", "素材缺失 {count} 项").format(count=len(state.missing_resources)))
    return " · ".join(parts)
