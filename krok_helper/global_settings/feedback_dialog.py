"""Native, modeless feedback and issue lookup in the workbench."""

from __future__ import annotations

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
    TaskStatusLabel,
    reveal_content,
)

from .feedback_client import PROJECTS, FeedbackClient, receipts, save_receipts, validate
from .feedback_verification import Verification

_ERRORS = {
    "invalid_fields": "标题需 3 至 120 字，描述需 8 至 6000 字，日志最多 8000 字。请移除密钥和异常字符。",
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
    style_inset_edit(edit)
    return edit


def _field(label, control, *, limit=None):
    column = QVBoxLayout()
    column.setSpacing(5)
    caption = StrongBodyLabel()
    _bind(caption.setText, label)
    _bind(control.setAccessibleName, label)
    caption.setBuddy(control)
    header = QHBoxLayout()
    header.addWidget(caption)
    if limit:
        counter = CaptionLabel()
        style_description(counter)
        header.addStretch()
        header.addWidget(counter)

        def update_count():
            length = (control.document().characterCount() - 1 if isinstance(control, PlainTextEdit)
                      else len(control.text().encode("utf-16-le")) // 2)
            counter.setText(f"{length} / {limit}")

        control.textChanged.connect(update_count)
        update_count()
    column.addLayout(header)
    column.addWidget(control)
    return column


def _project():
    combo = StyledComboBox()
    combo.addItem("Lin-K Lyrics", userData="lin-k")
    combo.addItem("StrangeUtaGame (SUG)", userData="sug")
    return combo


class FeedbackDialog(ModelessDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        _bind(self.setWindowTitle, "Lin-K · 反馈中心")
        self.resize(720, min(660, self.screen().availableGeometry().height() - 90))
        self.setMinimumSize(600, 500)
        self.verification = Verification(self)
        self.verification.verified.connect(self._verified)
        self.verification.failed.connect(self._error)
        self.finished.connect(self._cancel_verification)
        QApplication.instance().aboutToQuit.connect(self.verification.cancel)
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
        self.submit = _button(FIF.SEND, "验证并提交", self._submit, primary=True)
        self.cancel = _button(FIF.CANCEL, "取消验证", self._cancel_verification)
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
        form.setContentsMargins(2, 4, 12, 4)
        form.setSpacing(12)
        form.addWidget(_label("提交后将在所选项目的 GitHub 仓库中创建公开 Issue。无需 GitHub 账号。", hint=True))
        row = QHBoxLayout()
        self.project = _project()
        self.kind = StyledComboBox()
        add_choice(self.kind, "Settings", "问题反馈", None, "bug")
        add_choice(self.kind, "Settings", "功能建议", None, "feature")
        row.addLayout(_field("反馈项目", self.project), 1)
        row.addLayout(_field("反馈类型", self.kind), 1)
        form.addLayout(row)
        self.title = _edit(120, "用一句话概括问题或建议")
        form.addLayout(_field("标题", self.title, limit=120))
        self.description = _edit(height=112)
        self.kind.currentIndexChanged.connect(self._description_hint)
        self._description_hint()
        form.addLayout(_field("详细描述", self.description, limit=6000), 1)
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
        self.logs = _edit(height=90, hint="仅粘贴相关片段，先移除姓名、路径和密钥等敏感信息。")
        self.logs.setMaximumHeight(120)
        extra.addLayout(_field("错误日志", self.logs, limit=8000))
        self.link = _edit(1000, "https://")
        extra.addLayout(_field("公开分享链接", self.link))
        extra.addWidget(_label("截图、ZIP 或 MP4 请先上传到自己的网盘。任何人都能看到这里填写的链接。", hint=True))
        form.addWidget(self.extra)
        self.extra.hide()
        self.consent = CheckBox()
        _bind(self.consent.setText, "我已移除个人信息和密钥，同意将以上内容公开到 GitHub。")
        panel_layout.addWidget(self.consent)
        panel_layout.addWidget(_label("提交时会打开系统浏览器完成人机验证。验证通过后，应用将自动提交。", hint=True))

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
        self.replies = PlainTextEdit()
        self.replies.setReadOnly(True)
        style_inset_edit(self.replies)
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
        self.notice.hide()

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():
            reveal_content(self.tabs, self.submit, self.search, duration=160, scale_from=0.975)

    def _description_hint(self):
        source = ("请描述操作步骤、实际结果和期望效果。" if self.kind.currentData() == "bug"
                  else "你想完成什么操作？希望软件怎样帮助你？")
        _bind(self.description.setPlaceholderText, source)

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
            "publicConsent": self.consent.isChecked(),
        }

    def _update_notice_theme(self):
        self.notice.set_role(self.notice.role)

    def _message(self, source, role=None, **fields):
        self.notice.set_role(role)
        _bind(self.notice.setText, source, **fields)
        self.notice.show()

    def _busy(self, phase):
        self._phase = phase
        self.tabs.setEnabled(not phase)
        self.stack.setEnabled(not phase)
        self.submit.setEnabled(not phase)
        self.search.setEnabled(not phase)
        self.cancel.setVisible(phase == "verify")

    def _error(self, code):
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
            return
        self._pending = fields
        self._busy("verify")
        self._message("请在系统浏览器中完成验证。返回后将自动提交。")
        self.verification.start()

    def _cancel_verification(self):
        if self._phase == "verify":
            self.verification.cancel()
            self._pending = None
            self._busy("")
            self._message("已取消验证，反馈尚未提交。")

    def _verified(self, token):
        if self._phase != "verify":
            return
        fields, self._pending = self._pending, None
        self._busy("submit")
        self._message("正在提交…")
        self.client.request(fields["project"], report={**fields, "turnstileToken": token})
        self.raise_()
        self.activateWindow()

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
        for edit in (self.title, self.description, self.version, self.platform, self.logs, self.link):
            edit.clear()
        self.consent.setChecked(False)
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
            messages.append(f"{reply['author']}{member}  ·  {date.toString('yyyy-MM-dd HH:mm')}\n{reply['body']}")
        position = self.replies.verticalScrollBar().value()
        self.empty.setVisible(not messages)
        self.replies.setVisible(bool(messages))
        if not messages:
            _bind(self.empty.setText, "暂时没有回复。")
        self.replies.setPlainText("\n\n".join(messages))
        self.replies.verticalScrollBar().setValue(position)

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
