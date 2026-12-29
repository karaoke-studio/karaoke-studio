"""Workbench file picker and per-file status for the native feedback dialog."""

from __future__ import annotations

from html import escape
from pathlib import Path

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import QFileDialog, QFrame, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    IconWidget,
    StrongBodyLabel,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from krok_helper.localization import bind_text, tr
from krok_helper.theme_workbench import palette, style_description, theme
from krok_helper.ui_kit import ElidedLabel
from krok_helper.ui_motion import ActionButton, DropHighlight, TaskStatusLabel

from .feedback_upload import MAX_BYTES, MAX_FILES, MIB, Attachment, UploadError


def _size(size):
    if size < 1024:
        return f"{size} B"
    if size < MIB:
        return f"{size / 1024:.1f} KiB"
    return f"{size / MIB:.1f} MiB"


class _DropZone(DropHighlight, QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("FeedbackDropZone")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 12, 10)
        row.setSpacing(12)
        icon = IconWidget(FIF.FOLDER_ADD, self)
        icon.setFixedSize(22, 22)
        row.addWidget(icon)
        captions = QVBoxLayout()
        captions.setSpacing(3)
        self.heading = StrongBodyLabel()
        captions.addWidget(self.heading)
        self.suggestion = CaptionLabel()
        self.hint = CaptionLabel()
        for label in (self.suggestion, self.hint):
            label.setWordWrap(True)
            style_description(label)
            captions.addWidget(label)
        row.addLayout(captions, 1)
        self.browse = ActionButton(FIF.ADD, "")
        self.browse.setAutoDefault(False)
        bind_text(self.browse.setText, "Settings", "添加附件")
        row.addWidget(self.browse)
        theme.changed.connect(self._apply_style)
        self._apply_style()

    def _apply_style(self):
        p = palette()
        self.setStyleSheet(
            f"#FeedbackDropZone {{ border: 1px dashed {p.input_border_hover}; "
            f"border-radius: 8px; background: {p.input_bg}; }}"
        )


class _FileRow(QWidget):
    def __init__(self, file):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 6, 0)
        layout.setSpacing(10)
        icon = {"video/mp4": FIF.VIDEO, "application/zip": FIF.ZIP_FOLDER}.get(file.mime, FIF.PHOTO)
        glyph = IconWidget(icon, self)
        glyph.setFixedSize(16, 16)
        layout.addWidget(glyph)
        name = ElidedLabel()
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.setText(file.path.name)
        name.setToolTip(f"<span>{escape(file.path.name)}</span>")
        name.setAccessibleName(file.path.name)
        layout.addWidget(name, 1)
        self.file_size = CaptionLabel(_size(file.size))
        style_description(self.file_size)
        layout.addWidget(self.file_size)
        self.state = TaskStatusLabel()
        layout.addWidget(self.state)
        self.remove = TransparentToolButton(FIF.CLOSE)
        self.remove.setIconSize(QSize(12, 12))
        self.remove.setFixedSize(28, 28)
        bind_text(self.remove.setToolTip, "Settings", "移除附件")
        bind_text(self.remove.setAccessibleName, "Settings", "移除附件")
        layout.addWidget(self.remove)


class AttachmentPicker(QWidget):
    changed = pyqtSignal()
    rejected = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.files: tuple[Attachment, ...] = ()
        self.prepared: tuple[Attachment, ...] = ()
        self.rows: list[_FileRow] = []
        self._locked = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.zone = _DropZone()
        self.zone.browse.clicked.connect(self._browse)
        layout.addWidget(self.zone)
        self._refresh_heading()
        theme.changed.connect(self._refresh_status_colors)

    def _refresh_status_colors(self):
        for row in self.rows:
            row.state.set_role(row.state.role)

    def set_suggestion(self, source):
        bind_text(self.zone.suggestion.setText, "Settings", source)
        bind_text(self.zone.browse.setAccessibleDescription, "Settings", source)

    def _refresh_heading(self):
        if self.files:
            bind_text(self.zone.heading.setText, "Settings", "私有附件  {count} / 5  ·  {size}",
                      count=len(self.files), size=_size(sum(f.size for f in self.prepared or self.files)))
        else:
            bind_text(self.zone.heading.setText, "Settings", "拖入图片、ZIP 或 MP4，最多 5 个")
        if self.video_indexes:
            hint = "超限视频仅上传压缩副本，原视频不变。" if self.prepared else "提交时会在本机压缩超限视频，原视频不变。"
        else:
            hint = "图片 ≤ 10 MiB，ZIP ≤ 50 MiB，MP4 超过 50 MiB 自动压缩，共 ≤ 80 MiB"
        bind_text(self.zone.hint.setText, "Settings", hint)
        self.zone.browse.setEnabled(not self._locked and len(self.files) < MAX_FILES)

    @property
    def video_indexes(self):
        return [i for i, file in enumerate(self.files) if file.needs_compression]

    def highlight(self, active):
        self.zone._set_drop_active(active)

    def set_locked(self, locked):
        self._locked = locked
        self.zone.setEnabled(not locked)
        self._refresh_heading()
        for row in self.rows:
            row.remove.setEnabled(not locked)

    def _browse(self):
        title = tr("Settings", "添加附件")
        files, _ = QFileDialog.getOpenFileNames(self, title, "", title + " (*.png *.jpg *.jpeg *.gif *.webp *.zip *.mp4)")
        self.add_files(files)

    def add_files(self, paths):
        if self._locked or not paths:
            return
        # Validate the whole selection before changing an existing draft.
        files = list(self.files)
        try:
            if len(files) + len(paths) > MAX_FILES:
                raise UploadError("attachment_count")
            for path in paths:
                path = Path(path)
                if any(path == f.path for f in files):
                    raise UploadError("attachment_duplicate")
                files.append(Attachment.inspect(path, allow_large_video=True))
            # Only the files sent unchanged have a known upload size so far.
            fixed = sum(f.size for f in files if not f.needs_compression)
            if fixed > MAX_BYTES or (fixed == MAX_BYTES and any(f.needs_compression for f in files)):
                raise UploadError("attachment_too_large")
        except UploadError as error:
            self.rejected.emit(str(error))
            return
        self._replace(tuple(files))

    def _remove(self, file):
        if not self._locked:
            self._replace(tuple(f for f in self.files if f != file))

    def clear(self):
        if self.files:
            self._replace(())

    def _replace(self, files):
        for row in self.rows:
            self.layout().removeWidget(row)
            row.hide()
            row.deleteLater()
        self.rows.clear()
        self.files = files
        self.prepared = ()
        for file in files:
            row = _FileRow(file)
            row.remove.clicked.connect(lambda _, f=file: self._remove(f))
            self.layout().addWidget(row)
            self.rows.append(row)
        self._refresh_heading()
        self.show_status()
        self.changed.emit()

    def set_prepared(self, files=()):
        self.prepared = files
        for index in self.video_indexes:
            text = _size(self.files[index].size)
            if files:
                text += " → " + _size(files[index].size)
            self.rows[index].file_size.setText(text)
        self._refresh_heading()
        self.show_status()

    def show_compression(self, index, percent):
        label = self.rows[index].state
        if percent == 100:
            label.set_role("success")
            bind_text(label.setText, "Settings", "已压缩")
        else:
            label.set_role("processing")
            bind_text(label.setText, "Settings", "压缩中 {percent}%", percent=percent)

    def show_status(self, completed=0, *, failed=None):
        for index, row in enumerate(self.rows):
            pending = self.files[index].needs_compression and not self.prepared
            if index < completed:
                source, role = "已上传", "success"
            elif index == failed:
                source, role = ("压缩失败" if pending else "上传失败"), "error"
            elif pending:
                source, role = "待压缩", None
            else:
                source, role = "待上传", None
            bind_text(row.state.setText, "Settings", source)
            row.state.set_role(role)

    def show_progress(self, index, percent):
        label = self.rows[index].state
        if label.role != "processing":
            self.show_status(index)
            label.set_role("processing")
        if percent == 100:
            bind_text(label.setText, "Settings", "等待确认")
        else:
            bind_text(label.setText, "Settings", "上传中 {percent}%", percent=percent)
