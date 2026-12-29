"""Local Markdown editing and read-only rendering for the feedback dialog."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl

from PyQt6.QtCore import QByteArray, QSize, Qt, QUrl
from PyQt6.QtGui import (
    QColor,
    QDesktopServices,
    QKeySequence,
    QPainter,
    QShortcut,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextDocumentFragment,
    QTextFormat,
)
from PyQt6.QtWidgets import QHBoxLayout, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon as FIF,
    TextBrowser,
    TransparentPushButton,
    TransparentToolButton,
)

from krok_helper.localization import bind_text, tr
from krok_helper.theme_workbench import palette, style_description

_FEATURES = (QTextDocument.MarkdownFeature.MarkdownDialectGitHub
             | QTextDocument.MarkdownFeature.MarkdownNoHTML)
_TOOLS = (
    ("heading", "小标题", "H"), ("bold", "加粗", "B"), ("italic", "斜体", "I"),
    ("strike", "删除线", "S"), ("quote", "引用", "❞"), ("bullet", "无序列表", None),
    ("ordered", "有序列表", "1."), ("task", "任务列表", FIF.CHECKBOX),
    ("inlineCode", "行内代码", FIF.CODE), ("fence", "代码块", FIF.COMMAND_PROMPT),
    ("link", "插入链接", FIF.LINK),
)
_PREFIX = {"heading": "### ", "quote": "> ", "bullet": "- ", "ordered": "1. ", "task": "- [ ] "}
_MARK = {"bold": "**", "italic": "*", "strike": "~~"}


def _preview_text(text):
    # Approximate the relay's automatic redaction without sending a draft to it.
    text = re.sub(r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{12,}", "[已隐藏]", text)
    text = re.sub(r"\b(?:bearer|basic)\s+[\w.+=/-]+", "[已隐藏]", text, flags=re.I)
    text = re.sub(r"""(\b(?:password|passwd|token|access_token|api[_-]?key|secret|cookie|authorization)\b["']?\s*[:=]\s*)[^\n]*""",
                  r"\1[已隐藏]", text, flags=re.I)
    text = re.sub(r"((?:[A-Z]:[\\/]Users[\\/]|/(?:home|Users)/))[^\\/\n]+", r"\1[用户]", text, flags=re.I)
    return re.sub(r"[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+", "[邮箱]", text, flags=re.ASCII).strip()


def _safe_link(url: QUrl) -> bool:
    # Match the relay's HTTPS policy, including on actual link activation.
    if (not url.isValid() or url.scheme() != "https" or url.userInfo() or url.port(443) != 443
            or not re.fullmatch(r"[a-z0-9.-]+\.[a-z][a-z0-9-]*", url.host(), re.I)
            or url.host().endswith((".localhost", ".local", ".internal"))):
        return False
    text = url.toString()
    if len(text) > 1000 or re.search(r"[\s<>\\@`|\[\]\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", text):
        return False
    return not any(re.search(r"password|passwd|token|secret|api[_-]?key|cookie|authorization", key, re.I)
                   for key, _ in parse_qsl(url.query(), keep_blank_values=True))


class _LocalDocument(QTextDocument):
    def loadResource(self, kind, url):
        # Refuse even local files, qrc: and data: before Qt can resolve an image.
        return QByteArray()


def _fragment(source: str, preview: bool) -> QTextDocumentFragment:
    doc = _LocalDocument()
    if preview:
        source = _preview_text(source)
    if len(source) > 32000 or re.search(r"^(?:[ \t]*>){24}|^(?:[^|\n]*\|){65}", source, re.M):
        doc.setPlainText(source)
    else:
        # Qt treats a single newline as a space. Issue comments keep line breaks.
        lines = source.split("\n")
        fence = ""
        for i, line in enumerate(lines):
            match = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
            if match:
                if not fence:
                    fence = match[1]
                elif match[1].startswith(fence) and not line[match.end():].strip():
                    fence = ""
            elif not fence and line.strip() and not line.endswith(("  ", "\\")) and i + 1 < len(lines):
                lines[i] += "  "
        doc.setMarkdown("\n".join(lines), _FEATURES)

    # Inspect the parsed document rather than trying to recognize all possible
    # Markdown link/image syntaxes with a regular expression. Work backwards so
    # UTF-16 offsets stay valid as image objects are replaced by their alt text.
    changes = []
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            part = it.fragment()
            if part.isValid():
                fmt = part.charFormat()
                if fmt.isImageFormat() or fmt.isAnchor() or (preview and "@" in part.text()):
                    changes.append((part.position(), part.length(), part.text(), fmt))
            it += 1
        block = block.next()
    cursor = QTextCursor(doc)
    following = None
    for offset, length, text, fmt in reversed(changes):
        suffix = ""
        cursor.setPosition(offset)
        cursor.setPosition(offset + length, QTextCursor.MoveMode.KeepAnchor)
        if fmt.isImageFormat():
            text = fmt.stringProperty(QTextFormat.Property.ImageAltText) or "▧"
            fmt = QTextCharFormat()
        elif fmt.isAnchor():
            destination = QUrl(fmt.anchorHref(), QUrl.ParsingMode.StrictMode)
            if not _safe_link(destination):
                fmt.setAnchor(False)
                fmt.clearProperty(QTextFormat.Property.AnchorHref)
                fmt.setFontUnderline(False)
                fmt.clearForeground()
            else:
                fmt.setToolTip(destination.toString())
                fmt.setForeground(QColor(palette().accent_badge_text))
                host = destination.host()
                if (following != (offset + length, fmt.anchorHref()) and text != host
                        and QUrl(text) != destination):
                    suffix = f" ({host})"
                following = offset, fmt.anchorHref()
        cursor.insertText(text.replace("@", "＠") if preview else text, fmt)
        if suffix:
            cursor.insertText(suffix, QTextCharFormat())
    return QTextDocumentFragment(doc)


class MarkdownView(TextBrowser):
    """Fluent QTextBrowser with no navigation, implicit resource loading or HTML."""

    def __init__(self):
        super().__init__()
        self.setDocument(_LocalDocument(self))
        self.document().setDefaultFont(self.font())
        self.setReadOnly(True)
        self.setAcceptDrops(False)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.anchorClicked.connect(self._open_link)

    @staticmethod
    def _open_link(url):
        if _safe_link(url):
            QDesktopServices.openUrl(url)

    def show_preview(self, text):
        self.clear()
        if text.strip():
            self.textCursor().insertFragment(_fragment(text, True))
        self.verticalScrollBar().setValue(0)

    def show_replies(self, messages):
        position = self.verticalScrollBar().value()
        self.clear()
        cursor = self.textCursor()
        header = QTextCharFormat()
        header.setFontWeight(600)
        header.setForeground(QColor(palette().text_secondary))
        for index, (author, body) in enumerate(messages):
            if index:
                cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
                cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
            cursor.insertText(author, header)
            cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
            # A malformed fence in one comment cannot absorb the next author's name.
            cursor.insertFragment(_fragment(body, False))
        self.verticalScrollBar().setValue(position)


def _units(text):
    return len(text.encode("utf-16-le")) // 2


def _format(text, start, end, action):
    """Return the replacement range, prefix, selected text and suffix."""
    selected = text[start:end]
    before = after = ""
    if action in _PREFIX:
        start = text.rfind("\n", 0, start) + 1
        if end > start and text[end - 1] == "\n":
            end -= 1
        end = text.find("\n", end)
        if end < 0:
            end = len(text)
        lines = text[start:end].split("\n")
        prefixes = [f"{i + 1}. " if action == "ordered" else _PREFIX[action] for i in range(len(lines))]
        remove = all(line.startswith(prefix) for line, prefix in zip(lines, prefixes))
        selected = "\n".join(line.removeprefix(prefix) if remove else prefix + line
                             for line, prefix in zip(lines, prefixes))
        if lines == [""]:
            before, selected = selected, ""
    elif action == "link":
        hint = tr("Settings", "链接文字")
        if re.fullmatch(r"https://\S+", selected, re.I):
            before, selected, after = "[", hint, f"]({selected})"
        else:
            before, selected, after = f"[{selected or hint}](", "https://", ")"
    else:
        ticks = max((len(run) for run in re.findall("`+", selected)), default=0) + 1
        if action == "fence" or (action == "inlineCode" and "\n" in selected):
            fence = "`" * max(3, ticks)
            before = ("\n" if start and text[start - 1] != "\n" else "") + fence + "\n"
            after = "\n" + fence + ("\n" if end < len(text) and text[end] != "\n" else "")
        else:
            mark = "`" * ticks if action == "inlineCode" else _MARK[action]
            pad = " " if action == "inlineCode" and (selected.startswith("`") or selected.endswith("`")) else ""
            before, after = mark + pad, pad + mark
            if text[:start].endswith(before) and text[end:].startswith(after):
                start -= len(before)
                end += len(after)
                before = after = ""
    return start, end, before, selected, after


class _ListButton(TransparentToolButton):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(palette().text_primary))
        if not self.isEnabled():
            painter.setOpacity(0.43)
        for y in (9, 14, 19):
            painter.drawRect(8, y, 2, 2)
            painter.drawRect(13, y, 10, 2)
        painter.end()


class MarkdownEditor(QWidget):
    def __init__(self, edit, on_limit):
        super().__init__()
        self.edit = edit
        self._on_limit = on_limit
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        tools = QHBoxLayout()
        tools.setSpacing(1)
        self.buttons = {}
        for action, name, icon in _TOOLS:
            if icon is None:
                button = _ListButton()
            elif isinstance(icon, str):
                button = TransparentToolButton()
                button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
                button.setText(icon)
                font = button.font()
                font.setBold(action in ("heading", "bold"))
                font.setItalic(action == "italic")
                font.setStrikeOut(action == "strike")
                button.setFont(font)
            else:
                button = TransparentToolButton(icon)
            button.setFixedSize(30, 29)
            button.setIconSize(QSize(15, 15))
            bind_text(button.setToolTip, "Settings", name)
            bind_text(button.setAccessibleName, "Settings", name)
            button.clicked.connect(lambda _, key=action: self.apply(key))
            self.buttons[action] = button
            tools.addWidget(button)
        tools.addStretch()
        hint = CaptionLabel("Markdown")
        style_description(hint)
        bind_text(hint.setToolTip, "Settings", "支持 Markdown。外部图片请通过私有附件上传。")
        tools.addWidget(hint)
        self.toggle = TransparentPushButton()
        self.toggle.setAutoDefault(False)
        self.toggle.clicked.connect(self.switch)
        tools.addWidget(self.toggle)
        layout.addLayout(tools)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.stack.setMinimumHeight(120)
        self.stack.addWidget(edit)
        self.preview = MarkdownView()
        bind_text(self.preview.setAccessibleName, "Settings", "Markdown 预览")
        bind_text(self.preview.setPlaceholderText, "Settings", "还没有可预览的内容。")
        self.stack.addWidget(self.preview)
        layout.addWidget(self.stack, 1)
        self.set_editing(True)
        for key, action in (("B", "bold"), ("I", "italic"), ("K", "link")):
            shortcut = QShortcut(QKeySequence("Ctrl+" + key), edit)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self.buttons[action].click)

    def set_editing(self, editing):
        if editing:
            self.preview.clear()
        else:
            self.preview.show_preview(self.edit.toPlainText())
        self.stack.setCurrentWidget(self.edit if editing else self.preview)
        for button in self.buttons.values():
            button.setEnabled(editing)
        self.toggle.setIcon(FIF.VIEW if editing else FIF.EDIT)
        bind_text(self.toggle.setText, "Settings", "预览" if editing else "编辑")

    def switch(self):
        self.set_editing(self.stack.currentWidget() is self.preview)
        self.stack.currentWidget().setFocus()

    def apply(self, action):
        cursor = self.edit.textCursor()
        text = self.edit.toPlainText()
        encoded = text.encode("utf-16-le")
        start = len(encoded[:cursor.selectionStart() * 2].decode("utf-16-le"))
        end = len(encoded[:cursor.selectionEnd() * 2].decode("utf-16-le"))
        start, end, before, selected, after = _format(text, start, end, action)
        replacement = before + selected + after
        if _units(text[:start] + replacement + text[end:]) > 6000:
            self._on_limit()
            return
        first = _units(text[:start])
        keep = QTextCursor.MoveMode.KeepAnchor
        cursor.setPosition(first)
        cursor.setPosition(_units(text[:end]), keep)
        cursor.beginEditBlock()
        cursor.insertText(replacement)
        cursor.endEditBlock()
        cursor.setPosition(first + _units(before))
        cursor.setPosition(first + _units(before + selected), keep)
        self.edit.setTextCursor(cursor)
        self.edit.setFocus()
