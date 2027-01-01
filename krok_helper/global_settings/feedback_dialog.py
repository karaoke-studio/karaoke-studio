"""Native, modeless feedback and issue lookup in the workbench."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import (
    QDateTime,
    QEvent,
    QRegularExpression,
    QSize,
    QSysInfo,
    Qt,
    QTimer,
    QUrl,
)
from PyQt6.QtGui import QDesktopServices, QRegularExpressionValidator
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    LineEdit,
    Pivot,
    PlainTextEdit,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentPushButton,
)
from qfluentwidgets import FluentIcon as FIF

from krok_helper.config import APP_VERSION
from krok_helper.localization import add_choice, bind_text, refresh_bound_text, tr
from krok_helper.qfluent_compat import (
    ModelessDialog,
    dialog_actions,
    dialog_layout,
    vertical_scroll_area,
)
from krok_helper.theme_workbench import (
    style_description,
    style_inset_edit,
    style_primary_button,
    theme,
)
from krok_helper.ui_kit import CardWidget, StyledComboBox
from krok_helper.ui_motion import (
    ActionButton,
    PrimaryActionButton,
    TaskProgressBar,
    TaskStatusLabel,
    reveal_content,
)

from .feedback_attachments import AttachmentPicker
from .feedback_client import PROJECTS, FeedbackClient, receipts, save_receipts, validate
from .feedback_markdown import MarkdownEditor, MarkdownView
from .feedback_upload import FeedbackUploader, UploadBatch
from .feedback_verification import Verification
from .feedback_video import VideoCompressor

# These final POST errors are guaranteed to precede publication on the relay.
_BEFORE_PUBLICATION = ("invalid_fields", "contact_required", "invalid_contact", "invalid_link",
                       "too_large", "rate_limited", "consent_required")

_ERRORS = {
    "invalid_fields": "标题需 3 至 120 字，描述需 8 至 6000 字，日志最多 8000 字。请移除密钥和异常字符。",
    "contact_required": "请填写联系方式。推荐使用 QQ 群昵称，也可以填 QQ 号或邮箱。",
    "invalid_contact": "联系方式请写在一行内，最多 254 字，请勿包含密钥或控制字符。",
    "invalid_link": "请填写有效的 HTTPS 分享链接，移除账号、密码和密钥。",
    "consent_required": "请确认同意公开提交。",
    "too_large": "内容过长，请缩短日志后再提交。",
    "callback_failed": "无法接收本机验证结果，请检查系统网络设置后重试。",
    "browser_failed": "无法打开系统浏览器，请检查默认浏览器设置。",
    "timeout": "验证已超时，请重新提交。",
    "verification_required": "请先完成人机验证。",
    "verification_failed": "验证已失效，请重新验证。",
    "verification_unavailable": "验证服务暂时不可用，请稍后重试。",
    "rate_limited": "操作过于频繁，请等一分钟再试。",
    "github_busy": "GitHub 当前繁忙，请稍后再试。",
    "github_rejected": "GitHub 未接受这条反馈，请检查是否重复或内容过长。",
    "not_found": "找不到反馈。请核对项目和编号，只能查询通过反馈中心提交的内容。",
    "submission_uncertain": "未能确认提交结果。请先检查项目的 Issues，避免重复提交。",
    "network": "查询失败，请检查网络后重试。",
    "attachment_count": "每条反馈最多添加 5 个附件。",
    "attachment_duplicate": "这个文件已在附件列表中。",
    "attachment_type": "请选择有效的 PNG、JPEG、GIF、WebP、ZIP 或 MP4 文件。",
    "attachment_too_large": "图片每张最多 10 MiB，ZIP 每个最多 50 MiB。含压缩后的视频共限 80 MiB。",
    "attachment_unreadable": "无法读取附件，请检查文件是否存在并可访问。",
    "screenshot_failed": "无法暂存截图，请检查临时目录权限和剩余磁盘空间。",
    "attachment_changed": "附件已更改，请移除后重新添加。",
    "attachment_mismatch": "附件校验失败，请移除后重新添加。",
    "attachment_conflict": "服务器仍在处理上一次上传，请稍后重试。",
    "attachment_interrupted": "附件上传中断，请检查网络后重试。反馈尚未提交。",
    "compression_tools": "压缩视频需要 FFmpeg 和 FFprobe，请在全局设置的工具页安装或配置。",
    "compression_failed": "视频压缩失败，请检查文件、FFmpeg 和临时磁盘空间，或改用分享链接。",
    "compression_limit": "视频太长或剩余空间不足，请截取关键片段、移除其他附件或改用分享链接。",
    "upload_expired": "上传已过期，请重新验证并上传附件。",
    "invalid_upload": "上传会话已失效，请重新验证。",
    "upload_claimed": "未能确认提交结果。请先检查项目的 Issues，避免重复提交。",
}


def _bind(setter, text, **fields):
    bind_text(setter, "Settings", text, **fields)


def _label(source="", *, hint=False):
    label = CaptionLabel() if hint else BodyLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if hint:
        style_description(label)
    if source:
        _bind(label.setText, source)
    return label


def _button(icon, source, slot, *, primary=False):
    button = (PrimaryActionButton if primary else TransparentPushButton)(icon, "")
    button.setAutoDefault(False)
    _bind(button.setText, source)
    button.clicked.connect(slot)
    if primary:
        style_primary_button(button)
    return button


def _edit(limit=None, hint=None, *, height=None):
    if height:
        edit = PlainTextEdit()
        edit.setMinimumHeight(height)
    else:
        edit = LineEdit()
        edit.setMaxLength(limit)
        edit.setClearButtonEnabled(True)
    if hint:
        _bind(edit.setPlaceholderText, hint)
    # A file dropped over a public text field must never insert its local path.
    edit.setAcceptDrops(False)
    style_inset_edit(edit)
    return edit


def _field(label, control, *, limit=None, body=None, guide=None):
    column = QVBoxLayout()
    column.setSpacing(5)
    caption = StrongBodyLabel()
    _bind(caption.setText, label)
    _bind(control.setAccessibleName, label)
    caption.setBuddy(control)
    header = QHBoxLayout()
    header.addWidget(caption)
    if guide is not None:
        header.setSpacing(10)
        header.addWidget(guide, 1)
    if limit:
        counter = CaptionLabel()
        style_description(counter)
        header.addStretch()
        header.addWidget(counter)

        def update_count():
            length = (control.document().characterCount() - 1 if isinstance(control, PlainTextEdit)
                      else len(control.text().encode("utf-16-le")) // 2)
            counter.setText(f"{length} / {limit}")
            if guide is not None:
                guide.setVisible(length > 0)

        control.textChanged.connect(update_count)
        update_count()
    column.addLayout(header)
    column.addWidget(body if body is not None else control, 1 if isinstance(control, PlainTextEdit) else 0)
    return column


def _project():
    combo = StyledComboBox()
    combo.addItem("Lin-K Lyrics", userData="lin-k")
    combo.addItem("StrangeUtaGame (SUG)", userData="sug")
    return combo


class FeedbackDialog(ModelessDialog):
    def __init__(self, parent=None, *, ffmpeg_directory=None):
        super().__init__(parent)
        _bind(self.setWindowTitle, "Lin-K · 反馈中心")
        self.resize(740, min(752, self.screen().availableGeometry().height() - 90))
        self.setMinimumSize(600, 500)
        self.setAcceptDrops(True)
        self.verification = Verification(self)
        self.verification.verified.connect(self._verified)
        self.verification.failed.connect(self._error)
        self.finished.connect(self._cancel)
        QApplication.instance().aboutToQuit.connect(self._cancel)
        self.uploader = FeedbackUploader(self)
        self.uploader.progress.connect(self._upload_progress)
        self.uploader.finished.connect(self._upload_finished)
        self._ffmpeg_directory = ffmpeg_directory
        self.compressor = VideoCompressor(self)
        self.compressor.progress.connect(self._compression_progress)
        self.compressor.finished.connect(self._compression_finished)
        self._batch: UploadBatch | None = None
        self.client = FeedbackClient(self)
        self.client.finished.connect(self._response)
        self._phase = ""
        self._pending = None
        self._issue = None
        self._comments = []
        self._just_sent = False

        outer = dialog_layout(self, spacing=12)
        heading = SubtitleLabel(self)
        _bind(heading.setText, "反馈中心")
        self.tabs = Pivot(self)
        self.tabs.addItem("write", "提交反馈")
        self.tabs.addItem("status", "查询进度")
        outer.addLayout(dialog_actions(self.tabs, leading=heading))
        self.stack = QStackedWidget(self)
        outer.addWidget(self.stack, 1)
        self.notice = TaskStatusLabel()
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        theme.changed.connect(self._update_notice_theme)
        self._build_editor()
        self._build_lookup()
        self.notice.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notice.hide()
        outer.addWidget(self.notice)
        self.progress = TaskProgressBar()
        self.progress.setRange(0, 100)
        _bind(self.progress.setAccessibleName, "附件上传进度")
        self.progress.hide()
        outer.addWidget(self.progress)
        self.submit = _button(FIF.SEND, "验证并提交", self._submit, primary=True)
        self.cancel = _button(FIF.CLOSE, "取消验证", self._cancel)
        self.cancel.hide()
        self.search = _button(FIF.SEARCH, "查询反馈", self._query, primary=True)
        close = ActionButton(self)
        close.setAutoDefault(False)
        _bind(close.setText, "关闭")
        close.clicked.connect(self.close)
        outer.addLayout(dialog_actions(self.cancel, close, self.submit, self.search))
        self.tabs.currentItemChanged.connect(self._switch)
        self.tabs.setCurrentItem("write")
        self.retranslate_ui()

    def _build_editor(self):
        panel = QWidget()
        self.stack.addWidget(panel)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(10)
        card = CardWidget(padding=(16, 10, 6, 8))
        self.editor = vertical_scroll_area(card)
        card.createVBoxLayout().addWidget(self.editor)
        panel_layout.addWidget(card, 1)
        content = QWidget()
        self.editor.setWidget(content)
        content.setAutoFillBackground(False)
        self.editor.viewport().setAutoFillBackground(False)
        form = QVBoxLayout(content)
        form.setContentsMargins(2, 4, 10, 4)
        form.setSpacing(12)
        form.addWidget(_label("提交后将在所选项目的 GitHub 仓库中创建公开 Issue。无需 GitHub 账号。", hint=True))
        row = QHBoxLayout()
        self.project = _project()
        self.kind = StyledComboBox()
        add_choice(self.kind, "Settings", "问题反馈", None, "bug")
        add_choice(self.kind, "Settings", "功能建议", None, "feature")
        row.addLayout(_field("反馈项目", self.project), 7)
        row.addLayout(_field("反馈类型", self.kind), 6)
        form.addLayout(row)
        self.title = _edit(120)
        self.contact = _edit(254, "推荐填写 QQ 群昵称")
        _bind(self.contact.setToolTip, _ERRORS["contact_required"])
        _bind(self.contact.setAccessibleDescription, _ERRORS["contact_required"])
        subject = QHBoxLayout()
        subject.addLayout(_field("标题", self.title, limit=120), 7)
        subject.addLayout(_field("联系方式（必填，会公开）", self.contact), 6)
        form.addLayout(subject)
        self.description = _edit(height=106)
        self.description.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.writing_guide = _label(hint=True)
        self.markdown = MarkdownEditor(
            self.description, lambda: self._message("添加格式后将超过 6000 字，请先缩短描述。", "error"),
        )
        self.markdown.toggle.clicked.connect(lambda: self.editor.ensureWidgetVisible(self.markdown, 0, 6))
        form.addLayout(_field("详细描述", self.description, limit=6000, body=self.markdown,
                              guide=self.writing_guide), 1)
        self.attachments = AttachmentPicker()
        form.addWidget(self.attachments)
        self.kind.currentIndexChanged.connect(self._update_hints)
        self._update_hints()
        self.attachments.rejected.connect(lambda code: self._message(_ERRORS[code], "error"))
        self.attachments.changed.connect(self._selection_changed)
        self.project.currentIndexChanged.connect(self._selection_changed)
        self.expand = _button(FIF.CHEVRON_RIGHT_MED, "版本、日志和附件链接（选填）", self._toggle_extra)
        self.expand.setIconSize(QSize(12, 12))
        disclosure = QHBoxLayout()
        disclosure.addWidget(self.expand)
        disclosure.addStretch()
        self.fill = _button(FIF.INFO, "填入版本和系统", self._fill_environment)
        self.fill.hide()
        disclosure.addWidget(self.fill)
        form.addLayout(disclosure)
        self.extra = QWidget()
        extra = QVBoxLayout(self.extra)
        extra.setContentsMargins(0, 0, 0, 0)
        environment = QHBoxLayout()
        self.version = _edit(60)
        self.platform = _edit(100)
        environment.addLayout(_field("软件版本", self.version), 1)
        environment.addLayout(_field("系统环境", self.platform), 1)
        extra.addLayout(environment)
        self.logs = _edit(height=90, hint="这里的内容会公开，可以留空。建议将诊断包作为私有附件上传。")
        self.logs.setMaximumHeight(120)
        extra.addLayout(_field("错误日志", self.logs, limit=8000))
        self.link = _edit(1000, "https://")
        extra.addLayout(_field("公开分享链接", self.link))
        extra.addWidget(_label("这里填写的分享链接会在 Issue 中公开。", hint=True))
        form.addWidget(self.extra)
        self.extra.hide()
        self.attachment_consent = CheckBox()
        _bind(self.attachment_consent.setText, "同意将附件上传至 GitHub 私有仓库，仅授权维护者可访问，保留 30 天。")
        panel_layout.addWidget(self.attachment_consent)
        self.attachment_consent.hide()
        self.consent = CheckBox()
        _bind(self.consent.setText, "我同意公开联系方式、反馈正文、日志和链接，任何人都能在 GitHub 查看。")
        self.contact.textChanged.connect(lambda: self.consent.setChecked(False))
        panel_layout.addWidget(self.consent)
        self.verify_hint = _label("提交时会打开系统浏览器完成人机验证。验证通过后，应用将自动提交。", hint=True)
        panel_layout.addWidget(self.verify_hint)

    def _build_lookup(self):
        page = CardWidget(padding=(18, 16, 18, 16))
        self.stack.addWidget(page)
        layout = page.createVBoxLayout()
        self.history = QWidget()
        recent = QHBoxLayout(self.history)
        recent.setContentsMargins(0, 0, 0, 0)
        recent.addWidget(_label("本机最近提交"))
        self.recent = StyledComboBox()
        _bind(self.recent.setAccessibleName, "本机最近提交")
        _bind(self.recent.setPlaceholderText, "选择本机记录")
        self.recent.activated.connect(self._use_receipt)
        recent.addWidget(self.recent, 1)
        recent.addWidget(_button(FIF.DELETE, "清空本机记录", self._clear_history))
        layout.addWidget(self.history)
        row = QHBoxLayout()
        self.target = _project()
        self.number = _edit(9, "仅填写数字")
        self.number.setValidator(QRegularExpressionValidator(QRegularExpression("[1-9][0-9]{0,8}"), self.number))
        self.number.returnPressed.connect(self._query)
        row.addLayout(_field("反馈项目", self.target), 1)
        row.addLayout(_field("反馈编号", self.number), 1)
        layout.addLayout(row)
        self.subject = _label()
        self.subject.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.subject.hide()
        layout.addWidget(self.subject)
        self.replies = MarkdownView()
        _bind(self.replies.setAccessibleName, "反馈回复")
        self.replies.hide()
        self.empty = _label("选择项目，输入提交成功时获得的反馈编号。", hint=True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        layout.addWidget(self.replies, 1)
        self.github = _button(FIF.GITHUB, "在 GitHub 查看", self._open_issue)
        self.more = _button(FIF.MORE, "查看更多回复", self._load_more)
        self.more.hide()
        self.github.hide()
        layout.addLayout(dialog_actions(self.more, self.github))
        self.target.currentIndexChanged.connect(self._reset_result)
        self.number.textChanged.connect(self._reset_result)
        self._refresh_receipts()
        if self.recent.count():
            self._select_receipt(0)

    def _switch(self, key):
        self.stack.setCurrentIndex(0 if key == "write" else 1)
        self.submit.setVisible(key == "write")
        self.search.setVisible(key == "status")
        self.cancel.setVisible(key == "write" and self._batch is not None)
        self.notice.hide()

    def _accept_files(self, event):
        urls = event.mimeData().urls()
        if (self._phase or self.stack.currentIndex() != 0 or not urls
                or not event.possibleActions() & Qt.DropAction.CopyAction
                or not all(url.isLocalFile() and url.toLocalFile() for url in urls)):
            event.ignore()
            return False
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        return True

    def dragEnterEvent(self, event):
        self.attachments.highlight(self._accept_files(event))

    def dragLeaveEvent(self, event):
        self.attachments.highlight(False)
        event.accept()

    def dropEvent(self, event):
        self.attachments.highlight(False)
        if self._accept_files(event):
            self.attachments.add_files([url.toLocalFile() for url in event.mimeData().urls()])

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():
            reveal_content(self.tabs, self.submit, self.search, duration=160, scale_from=0.975)

    def _update_hints(self):
        if self.kind.currentData() == "bug":
            title = "例如，预览时歌词晚了半秒"
            prompts = (
                "问题出现前，你在哪个页面做了哪些操作？\n"
                "你预期会怎样，实际发生了什么？每次都能重现吗？\n"
                "请在下方上传诊断包，方便我们排查。"
            )
            guide = "操作步骤 · 预期与实际结果 · 出现频率"
            files = "在 Lin-K「全局设置 → 关于」点「生成诊断包」。文件夹会自动打开，请上传刚生成的 ZIP，也可附上截图或录屏。"
        else:
            title = "例如，给需要复查的歌词加标记"
            prompts = (
                "从一次实际操作说起，讲讲哪一步费事、希望怎么改。\n"
                "比如，打轴时有几句听不清，我得另记时间点。\n"
                "如果能标记这些句子，打完轴就能直接跳回来逐句复查。"
            )
            guide = "想做什么 · 哪里费事 · 怎样更方便"
            files = "有草图、截图或短视频的话，可以标出你想改的地方。"
        _bind(self.title.setPlaceholderText, title)
        _bind(self.description.setPlaceholderText, prompts)
        _bind(self.description.setAccessibleDescription, guide)
        _bind(self.writing_guide.setText, guide)
        self.attachments.set_suggestion(files)

    def _toggle_extra(self):
        opening = self.extra.isHidden()
        self.extra.setVisible(opening)
        self.fill.setVisible(opening)
        self.expand.setIcon(FIF.CHEVRON_DOWN_MED if opening else FIF.CHEVRON_RIGHT_MED)
        if opening:
            QTimer.singleShot(0, self._reveal_extra)

    def _reveal_extra(self):
        self.editor.ensureWidgetVisible(self.extra, 0, 8)
        reveal_content(self.extra, duration=150)

    def _fill_environment(self):
        if not self.version.text().strip():
            self.version.setText(f"Lin-K {APP_VERSION}")
        if not self.platform.text().strip():
            self.platform.setText(QSysInfo.prettyProductName())

    def _fields(self):
        return {
            "project": self.project.currentData(), "type": self.kind.currentData(),
            "title": self.title.text().strip(), "description": self.description.toPlainText().strip(),
            "version": self.version.text().strip(), "platform": self.platform.text().strip(),
            "logs": self.logs.toPlainText().strip(), "attachmentUrl": self.link.text().strip(),
            "publicContact": self.contact.text().strip(), "publicConsent": self.consent.isChecked(),
        }

    def _update_notice_theme(self):
        self.notice.set_role(self.notice.role)
        if hasattr(self, "markdown") and not self.markdown.preview.isHidden():
            scroll = self.markdown.preview.verticalScrollBar()
            position = scroll.value()
            self.markdown.preview.show_preview(self.description.toPlainText())
            scroll.setValue(position)
        self._show_replies()

    def _message(self, source, role=None, **fields):
        self.notice.set_role(role)
        _bind(self.notice.setText, source, **fields)
        self.notice.show()

    def _busy(self, phase):
        self._phase = phase
        self.tabs.setEnabled(not phase)
        # Keep the scroll area usable while files are being sent.
        self.stack.setEnabled(phase != "read")
        for control in (self.project, self.kind, self.title, self.contact, self.markdown, self.expand,
                        self.fill, self.extra, self.attachment_consent, self.consent):
            control.setEnabled(not phase)
        self.attachments.set_locked(bool(phase))
        self.submit.setEnabled(not phase)
        self.search.setEnabled(not phase)
        self.progress.setVisible(phase in ("compress", "upload") or (phase == "submit" and self._batch is not None))
        _bind(self.progress.setAccessibleName, "视频压缩进度" if phase == "compress" else "附件上传进度")
        retry = not phase and self._batch is not None
        self.verify_hint.setVisible(not phase and not (retry and self._batch.ticket))
        self.cancel.setVisible(phase in ("compress", "verify", "upload") or (retry and self.stack.currentIndex() == 0))
        _bind(self.cancel.setText, {"compress": "取消压缩", "verify": "取消验证"}.get(phase, "取消上传"))
        action = "验证并提交"
        if retry:
            action = "重试提交" if self._batch.completed == len(self._batch.files) else "重试上传"
        _bind(self.submit.setText, action)
        self.submit.setIcon(FIF.SYNC if retry else FIF.SEND)

    def _selection_changed(self):
        self.attachment_consent.setChecked(False)
        self.attachment_consent.setVisible(bool(self.attachments.files))
        if self._batch:
            self._discard_upload()
            self._busy("")
        self.notice.hide()
        if self.attachments.files:
            QTimer.singleShot(0, self._reveal_files)

    def _reveal_files(self):
        self.editor.ensureWidgetVisible(self.attachments, 0, 6)

    def _discard_upload(self):
        batch, self._batch = self._batch, None
        if batch:
            self.uploader.cancel(batch)
            self.attachments.set_prepared()

    def _error(self, code):
        if self._phase == "verify":
            self._discard_upload()
        self._pending = None
        self._busy("")
        self._message(_ERRORS.get(code, "反馈服务暂时不可用，请稍后重试。"), "error")

    def _submit(self):
        if self._phase:
            return
        fields = self._fields()
        error = validate(fields)
        if error:
            self._error(error)
            if error in ("contact_required", "invalid_contact"):
                self.contact.setFocus()
                self.editor.ensureWidgetVisible(self.contact)
            return
        if self.attachments.files and not self.attachment_consent.isChecked():
            self._message("请先确认同意上传私有附件。", "error")
            self.attachment_consent.setFocus()
            return
        self._pending = fields
        if self._batch:
            if self._batch.ticket and not self._batch.expired():
                if self._batch.completed == len(self._batch.files):
                    self._send_report()
                else:
                    self._start_upload()
                return
            self._discard_upload()
        if self.attachments.video_indexes:
            self._batch = UploadBatch(fields["project"], self.attachments.files)
            self._busy("compress")
            self.progress.setValue(0)
            self.attachments.show_status()
            self._message("正在准备压缩视频…", "processing")
            QTimer.singleShot(0, self._reveal_files)
            folder = self._ffmpeg_directory().strip() if self._ffmpeg_directory else ""
            self.compressor.start(self._batch, Path(folder).expanduser() if folder else None)
            return
        self._verify()

    def _compression_progress(self, batch, index, percent):
        if batch is not self._batch or self._phase != "compress":
            return
        indexes = self.attachments.video_indexes
        position = indexes.index(index)
        self.attachments.show_compression(index, percent)
        self.progress.setValue((position * 100 + percent) // len(indexes))
        self._message("正在本机压缩视频 {current} / {total}  ·  {percent}%", "processing",
                      current=position + 1, total=len(indexes), percent=percent)

    def _compression_finished(self, batch, error):
        if batch is not self._batch or self._phase != "compress":
            return
        if error:
            self._discard_upload()
            self.attachments.show_status(failed=batch.current)
            self._error(error)
            return
        self.attachments.set_prepared(batch.files)
        self._verify()

    def _verify(self):
        self._busy("verify")
        self._message("请在系统浏览器中完成验证。返回后将自动提交。")
        self.verification.start()

    def _cancel(self):
        if self._phase == "verify":
            self.verification.cancel()
            self._discard_upload()
            self._pending = None
            self._busy("")
            self._message("已取消验证，反馈尚未提交。")
        elif self._batch and self._phase != "submit":
            compressing = self._phase == "compress"
            self._discard_upload()
            self._pending = None
            self._busy(self._phase if self._phase == "read" else "")
            if compressing:
                self._message("已取消压缩，原视频和反馈草稿已保留。")
            elif self.stack.currentIndex() == 0:
                self._message("已取消上传，反馈尚未提交。所选文件已保留。")

    def _verified(self, token):
        if self._phase != "verify":
            return
        if self.attachments.files:
            if self._batch is None:
                self._batch = UploadBatch(self._pending["project"], self.attachments.files)
            self._start_upload(token)
        else:
            self._send_report(token)
        self.raise_()
        self.activateWindow()

    def _start_upload(self, token=""):
        self._busy("upload")
        self._last_progress = None
        self.progress.setValue(0)
        self._message("正在准备附件…", "processing")
        QTimer.singleShot(0, self._reveal_files)
        self.uploader.start(self._batch, token)

    def _upload_progress(self, batch, index, sent):
        if batch is not self._batch or self._phase != "upload":
            return
        total = sum(f.size for f in batch.files)
        current = sum(f.size for f in batch.files[:index]) + sent
        # Reserve 100% for the relay's last acknowledgement.
        percent = min(99, current * 100 // total)
        file_percent = sent * 100 // batch.files[index].size
        if self._last_progress == (index, file_percent, percent):
            return
        self._last_progress = (index, file_percent, percent)
        self.attachments.show_progress(index, file_percent)
        self.progress.setValue(percent)
        self._message("正在上传附件 {current} / {total}  ·  总进度 {percent}%", "processing",
                      current=index + 1, total=len(batch.files), percent=percent)

    def _upload_finished(self, batch, error):
        # Cancel/close can arrive after the last PUT but before this queued signal.
        if batch is not self._batch or self._phase != "upload":
            return
        if error or not batch.ticket or batch.completed != len(batch.files):
            if error in ("invalid_upload", "upload_expired", "upload_claimed"):
                batch.clear_copies()
                self._batch = None
                self.attachments.set_prepared()
            elif error in ("attachment_changed", "attachment_mismatch"):
                self._discard_upload()
                self.attachments.show_status(failed=batch.current)
            else:
                self.attachments.show_status(batch.completed, failed=batch.current)
            self._error(error if error in _ERRORS else "attachment_interrupted")
            return
        self.progress.setValue(100)
        self.attachments.show_status(batch.completed)
        self._send_report()

    def _send_report(self, token=""):
        fields, self._pending = self._pending, None
        self._busy("submit")
        self._message("正在提交…")
        if self._batch:
            self.client.request(fields["project"], report=fields, upload_token=self._batch.ticket)
        else:
            self.client.request(fields["project"], report={**fields, "turnstileToken": token})

    def _refresh_receipts(self):
        self.recent.clear()
        for key in receipts():
            project, number = key.split("/")
            self.recent.addItem(("Lin-K" if project == "lin-k" else "SUG") + " #" + number, userData=key)
        self.history.setVisible(self.recent.count() > 0)

    def _clear_history(self):
        if save_receipts([]):
            self._refresh_receipts()
            self._message("已清空本机记录，GitHub 上的反馈仍然保留。")
        else:
            self._message("未能更新本机记录。")

    def _select_receipt(self, index):
        project, number = self.recent.itemData(index).split("/")
        self.target.setCurrentIndex(self.target.findData(project))
        self.number.setText(number)

    def _use_receipt(self, index):
        if index >= 0 and not self._phase:
            self._select_receipt(index)
            self._query()

    def _reset_result(self):
        key = f"{self.target.currentData()}/{self.number.text()}"
        self.recent.setCurrentIndex(self.recent.findData(key))
        self._issue = None
        self._comments.clear()
        self._just_sent = False
        self.subject.hide()
        self.github.hide()
        self.more.hide()
        self.replies.clear()
        self.replies.hide()
        _bind(self.empty.setText, "选择项目，输入提交成功时获得的反馈编号。")
        self.empty.show()
        self.notice.hide()

    def _query(self):
        if self._phase:
            return
        if not self.number.hasAcceptableInput():
            self._message("请输入有效的反馈编号。")
            return
        self._reset_result()
        self._lookup(1)

    def _lookup(self, page):
        self._busy("read")
        if not self._just_sent:
            self._message("正在查询…")
        self.client.request(self.target.currentData(), int(self.number.text()), page)

    def _load_more(self):
        if not self._phase and self._issue and self._issue.get("nextPage"):
            self._just_sent = False
            self._lookup(self._issue["nextPage"])

    def _submitted(self, number):
        project = self.project.currentData()
        key = f"{project}/{number}"
        saved = save_receipts([key, *(item for item in receipts() if item != key)])
        self._refresh_receipts()
        self.markdown.set_editing(True)
        for edit in (self.title, self.contact, self.description, self.version, self.platform, self.logs, self.link):
            edit.clear()
        self.consent.setChecked(False)
        self.attachments.clear()
        if not self.extra.isHidden():
            self._toggle_extra()
        self.editor.verticalScrollBar().setValue(0)
        self.tabs.setCurrentItem("status")
        self.target.setCurrentIndex(self.target.findData(project))
        self.number.setText(str(number))
        self._reset_result()
        self._just_sent = True
        self.github.show()
        self._message("提交成功，反馈编号 #{n}。" if saved else "提交成功，请记下反馈编号 #{n}。", "success", n=number)
        self._lookup(1)

    def _response(self, data):
        phase = self._phase
        if phase == "submit" and self._batch and data.get("error") not in _BEFORE_PUBLICATION:
            # Never DELETE or replay a possibly completed final POST.
            self._batch = None
            self.attachments.set_prepared()
        self._busy("")
        if data.get("error"):
            if phase == "read" and self._just_sent:
                self._message("提交成功，反馈编号 #{n}。详情暂时无法加载，请稍后查询。", n=self.number.text())
            else:
                self._error(data["error"])
        elif phase == "submit":
            self._submitted(data["number"])
        elif phase == "read":
            self._issue = data
            self._comments.extend(data["comments"])
            self._show_replies()
            self.github.show()
            self.more.setVisible(bool(data.get("nextPage")))
            self.notice.setVisible(self._just_sent)

    def _show_replies(self):
        item = self._issue
        if not item:
            return
        state = tr("Settings", "已关闭" if item["state"] == "closed" else "处理中")
        self.subject.setText(f"{state}  ·  #{item['number']}  {item['title']}")
        self.subject.show()
        messages = []
        for reply in self._comments:
            date = QDateTime.fromString(reply["createdAt"], Qt.DateFormat.ISODate).toLocalTime()
            member = "  ·  " + tr("Settings", "项目成员") if reply.get("maintainer") else ""
            author = f"{reply['author']}{member}  ·  {date.toString('yyyy-MM-dd HH:mm')}"
            messages.append((author, reply["body"]))
        self.empty.setVisible(not messages)
        self.replies.setVisible(bool(messages))
        if not messages:
            _bind(self.empty.setText, "暂时没有回复。")
        self.replies.show_replies(messages)

    def _open_issue(self):
        repo = PROJECTS[self.target.currentData()]
        url = f"https://github.com/karaoke-studio/{repo}/issues/{self.number.text()}"
        if not QDesktopServices.openUrl(QUrl(url)):
            self._message("无法打开浏览器，请手动访问 {url}", url=url)

    def retranslate_ui(self):
        refresh_bound_text(self)
        self.tabs.setItemText("write", tr("Settings", "提交反馈"))
        self.tabs.setItemText("status", tr("Settings", "查询进度"))
        self._show_replies()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "notice"):
            self.retranslate_ui()
