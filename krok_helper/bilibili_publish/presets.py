"""Persisted preferences and template management for step 7 (Bilibili publish).

Stores the last chosen partition, pinned tags, title templates (with optional
auto-fill) and description/dynamic templates inside ``AppSettings.bilibili_publish``.
"""

from __future__ import annotations

import copy
import datetime
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    FlowLayout,
    FluentIcon as FIF,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentPushButton,
)

from krok_helper.localization import bind_text
from krok_helper.qfluent_compat import ModelessDialog, show_fluent_info
from krok_helper.workspace_switcher import WorkspaceSwitcher

from .mention_edit import MentionTextEdit
from .models import TAG_MAX_COUNT, TITLE_MAX_LENGTH
from .widgets import CONTEXT, _t, caption, field_label, palette, themed, tint

__all__ = [
    "DESC_PLACEHOLDERS",
    "TITLE_PLACEHOLDERS",
    "DescTemplate",
    "PublishPreferences",
    "PublishTemplatesDialog",
    "TitleTemplate",
    "render_template",
]

TITLE_PLACEHOLDERS: tuple[tuple[str, str], ...] = (
    ("filename", "视频文件名"),
    ("date", "当天日期"),
)
DESC_PLACEHOLDERS: tuple[tuple[str, str], ...] = (
    ("title", "稿件标题"),
    ("filename", "视频文件名"),
    ("parts", "分P列表"),
    ("date", "当天日期"),
)


KNOWN_MENTIONS_MAX = 200


def _clean_mentions(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    cleaned = {str(name).strip(): str(uid).strip() for name, uid in raw.items()
               if str(name).strip() and str(uid).strip() not in ("", "0")}
    return dict(list(cleaned.items())[-KNOWN_MENTIONS_MAX:])


def _new_id() -> str:
    return uuid.uuid4().hex[:10]


def _clean_tags(tags: Sequence[Any]) -> list[str]:
    result: list[str] = []
    for item in tags:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
            if len(result) >= TAG_MAX_COUNT:
                break
    return result


def render_template(template: str, values: Mapping[str, str]) -> str:
    """Substitute only known ``{key}`` tokens in a single pass.

    Unknown braces or unbalanced ``{`` / ``}`` stay untouched, and substituted
    values are never re-expanded.
    """

    if not template or not values:
        return template
    pattern = re.compile(r"\{(" + "|".join(re.escape(key) for key in values) + r")\}")
    return pattern.sub(lambda match: values[match.group(1)], template)


def today_date_text() -> str:
    return datetime.date.today().isoformat()


@dataclass
class TitleTemplate:
    id: str
    name: str
    template: str

    def to_dict(self) -> dict[str, str]:
        return {"id": self.id, "name": self.name, "template": self.template}

    @classmethod
    def from_dict(cls, raw: Any) -> "TitleTemplate | None":
        if not isinstance(raw, dict):
            return None
        template = str(raw.get("template") or "")
        name = str(raw.get("name") or "").strip()
        if not name and not template.strip():
            return None
        tid = str(raw.get("id") or "").strip() or _new_id()
        return cls(id=tid, name=name or template.strip()[:24], template=template)


@dataclass
class DescTemplate:
    id: str
    name: str
    desc: str = ""
    dynamic: str = ""
    # Users @-ed in ``desc`` (name → uid), so the template's @ links wherever it is used.
    mentions: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "name": self.name, "desc": self.desc, "dynamic": self.dynamic}
        if self.mentions:
            data["mentions"] = dict(self.mentions)
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "DescTemplate | None":
        if not isinstance(raw, dict):
            return None
        desc = str(raw.get("desc") or "")
        dynamic = str(raw.get("dynamic") or "")
        name = str(raw.get("name") or "").strip()
        if not name and not desc.strip() and not dynamic.strip():
            return None
        tid = str(raw.get("id") or "").strip() or _new_id()
        return cls(id=tid, name=name or (desc.strip().splitlines()[0][:24] if desc.strip() else dynamic.strip()[:24]),
                   desc=desc, dynamic=dynamic, mentions=_clean_mentions(raw.get("mentions")))


def _clean_keys(raw: Any) -> list[str]:
    """Distinct non-empty strings, in order; anything else is dropped."""

    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(item for item in raw if isinstance(item, str) and item))


# Which Bilibili account step 7 uses: its own sign-in, or the one step 1 (download) signed in.
ACCOUNT_SOURCE_OWN = "own"
ACCOUNT_SOURCE_DOWNLOAD = "download"
ACCOUNT_SOURCES = (ACCOUNT_SOURCE_OWN, ACCOUNT_SOURCE_DOWNLOAD)


@dataclass
class PublishPreferences:
    """User preferences persisted in ``AppSettings.bilibili_publish``."""

    last_tid: int = 0
    last_human_type: int = 0
    pinned_tags: list[str] = field(default_factory=list)
    title_templates: list[TitleTemplate] = field(default_factory=list)
    default_title_template_id: str = ""
    auto_fill_title: bool = True
    desc_templates: list[DescTemplate] = field(default_factory=list)
    default_desc_template_id: str = ""
    # The cover dialog's 「双比例同步改动」, remembered for the next cover.
    cover_synced: bool = True
    # Users picked for an @ in a description (name → uid): their ``@name`` links in later
    # descriptions and templates too. Most recent last, at most KNOWN_MENTIONS_MAX.
    known_mentions: dict[str, str] = field(default_factory=dict)
    # Before step 7 had an account of its own it always used step 1's; keep that until
    # the user signs in here or picks the account themselves.
    account_source: str = ACCOUNT_SOURCE_DOWNLOAD
    # 「复用历史稿件」 fields the user left unticked last time; the rest start ticked.
    reuse_skipped_fields: list[str] = field(default_factory=list)

    def remember_mentions(self, mentions: dict[str, str]) -> bool:
        """Add ``mentions`` as the most recent; True when anything changed."""

        before = list(self.known_mentions.items())
        for name, uid in mentions.items():
            self.known_mentions.pop(name, None)
            self.known_mentions[name] = uid
        self.known_mentions = _clean_mentions(self.known_mentions)
        return list(self.known_mentions.items()) != before

    def default_title_template(self) -> TitleTemplate | None:
        if not self.title_templates:
            return None
        for item in self.title_templates:
            if item.id == self.default_title_template_id:
                return item
        return self.title_templates[0]

    def default_desc_template(self) -> DescTemplate | None:
        if not self.desc_templates:
            return None
        for item in self.desc_templates:
            if item.id == self.default_desc_template_id:
                return item
        return self.desc_templates[0]

    def normalize(self) -> None:
        self.last_tid = max(0, int(self.last_tid or 0))
        self.last_human_type = max(0, int(self.last_human_type or 0))
        self.pinned_tags = _clean_tags(self.pinned_tags)
        self.known_mentions = _clean_mentions(self.known_mentions)
        if self.account_source not in ACCOUNT_SOURCES:
            self.account_source = ACCOUNT_SOURCE_DOWNLOAD
        self.reuse_skipped_fields = _clean_keys(self.reuse_skipped_fields)
        title_ids = {item.id for item in self.title_templates}
        if self.default_title_template_id not in title_ids:
            self.default_title_template_id = self.title_templates[0].id if self.title_templates else ""
        desc_ids = {item.id for item in self.desc_templates}
        if self.default_desc_template_id not in desc_ids:
            self.default_desc_template_id = self.desc_templates[0].id if self.desc_templates else ""

    def to_dict(self) -> dict[str, Any]:
        self.normalize()
        return {
            "last_tid": self.last_tid,
            "last_human_type": self.last_human_type,
            "pinned_tags": list(self.pinned_tags),
            "title_templates": [item.to_dict() for item in self.title_templates],
            "default_title_template_id": self.default_title_template_id,
            "auto_fill_title": bool(self.auto_fill_title),
            "desc_templates": [item.to_dict() for item in self.desc_templates],
            "default_desc_template_id": self.default_desc_template_id,
            "cover_synced": bool(self.cover_synced),
            "known_mentions": dict(self.known_mentions),
            "account_source": self.account_source,
            "reuse_skipped_fields": list(self.reuse_skipped_fields),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "PublishPreferences":
        if not isinstance(raw, dict):
            return cls()
        try:
            last_tid = max(0, int(raw.get("last_tid") or 0))
        except (TypeError, ValueError):
            last_tid = 0
        try:
            last_human_type = max(0, int(raw.get("last_human_type") or 0))
        except (TypeError, ValueError):
            last_human_type = 0
        raw_pins = raw.get("pinned_tags")
        pinned_tags = _clean_tags(raw_pins) if isinstance(raw_pins, list) else []
        title_templates = [
            item
            for entry in (raw.get("title_templates") if isinstance(raw.get("title_templates"), list) else [])
            if (item := TitleTemplate.from_dict(entry)) is not None
        ]
        desc_templates = [
            item
            for entry in (raw.get("desc_templates") if isinstance(raw.get("desc_templates"), list) else [])
            if (item := DescTemplate.from_dict(entry)) is not None
        ]
        prefs = cls(
            last_tid=last_tid,
            last_human_type=last_human_type,
            pinned_tags=pinned_tags,
            title_templates=title_templates,
            default_title_template_id=str(raw.get("default_title_template_id") or ""),
            auto_fill_title=bool(raw.get("auto_fill_title", True)),
            desc_templates=desc_templates,
            default_desc_template_id=str(raw.get("default_desc_template_id") or ""),
            cover_synced=bool(raw.get("cover_synced", True)),
            known_mentions=_clean_mentions(raw.get("known_mentions")),
            account_source=str(raw.get("account_source") or ACCOUNT_SOURCE_DOWNLOAD),
            reuse_skipped_fields=_clean_keys(raw.get("reuse_skipped_fields")),
        )
        prefs.normalize()
        return prefs


class _TokenButton(QPushButton):
    """Small clickable placeholder pill that inserts ``{key}`` at the cursor."""

    def __init__(self, key: str, desc_source: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setText(f"+ {{{key}}}  {_t(desc_source)}")
        themed(self, lambda: (
            "QPushButton {"
            f" background: {tint(palette().accent_primary, 0.08)};"
            f" border: 1px solid {tint(palette().accent_primary, 0.28)};"
            f" border-radius: 11px; padding: 2px 9px; color: {palette().accent_hover};"
            " font-size: 12px;"
            "}"
            f"QPushButton:hover {{ border-color: {palette().accent_primary};"
            f" background: {tint(palette().accent_primary, 0.16)}; }}"
        ))


def _styled_list(parent: QWidget) -> QListWidget:
    widget = QListWidget(parent)
    widget.setObjectName("PublishTemplateList")
    widget.setFrameShape(QFrame.Shape.NoFrame)
    widget.setSpacing(2)
    themed(widget, lambda: (
        f"#PublishTemplateList {{ background: {palette().table_header_bg};"
        f" border: 1px solid {palette().card_border}; border-radius: 8px; padding: 4px; outline: none; }}"
        f"#PublishTemplateList::item {{ border-radius: 6px; padding: 7px 10px; color: {palette().text_primary}; }}"
        f"#PublishTemplateList::item:hover {{ background: {palette().table_row_hover}; }}"
        f"#PublishTemplateList::item:selected {{ background: {tint(palette().accent_primary, 0.15)};"
        f" color: {palette().accent_hover}; font-weight: 600; }}"
    ))
    return widget


class PublishTemplatesDialog(ModelessDialog):
    """Manage saved title templates and description/dynamic templates."""

    def __init__(
        self,
        parent: QWidget | None,
        prefs: PublishPreferences,
        *,
        initial_tab: str = "title",
        sample_filename: str = "",
        sample_title: str = "",
        draft_title: str | None = None,
        draft_desc: tuple[str, str] | None = None,
        draft_mentions: Mapping[str, str] | None = None,
        search_mentions: Callable[[str], list] | None = None,
        fetch_avatars: Callable[[list], dict[str, bytes]] | None = None,
        run: Callable[..., Any] | None = None,
    ) -> None:
        """``search_mentions``/``fetch_avatars`` run through ``run`` (the page's background runner);
        without them the description box still links users already known, but cannot look up new ones."""

        super().__init__(parent.window() if parent is not None else None)
        self._search_mentions = search_mentions
        self._fetch_avatars = fetch_avatars
        self._run = run
        self._alive = True
        self.finished.connect(self._closed)
        self._prefs = copy.deepcopy(prefs)
        self._prefs.normalize()
        self.result_prefs: PublishPreferences = copy.deepcopy(self._prefs)
        self._sample_filename = sample_filename or _t("示例歌曲")
        self._sample_title = sample_title or _t("示例稿件标题")
        self._syncing_title = False
        self._syncing_desc = False
        self._last_desc_target: QWidget | None = None

        self.setWindowTitle(_t("投稿模板管理"))
        self.resize(700, 520)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(12)
        title_lbl = SubtitleLabel(_t("投稿模板管理"), self)
        top.addWidget(title_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        self.tab_switch = WorkspaceSwitcher(self)
        for key, source, icon in (("title", "标题模板", FIF.EDIT), ("desc", "简介与动态模板", FIF.MESSAGE)):
            btn = self.tab_switch.addItem(
                key, _t(source), onClick=lambda _checked=False, k=key: self._switch_tab(k), icon=icon
            )
            bind_text(btn.setText, CONTEXT, source)
        top.addWidget(self.tab_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(top)

        self.stack = QStackedWidget(self)
        self.title_tab = self._build_title_tab()
        self.desc_tab = self._build_desc_tab()
        self.stack.addWidget(self.title_tab)
        self.stack.addWidget(self.desc_tab)
        layout.addWidget(self.stack, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.save_button = PrimaryPushButton(_t("保存"), self)
        self.save_button.clicked.connect(self._accept)
        self.cancel_button = PushButton(_t("取消"), self)
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

        self._refresh_title_list()
        self._refresh_desc_list()

        if draft_title is not None:
            self._add_title_template(initial_content=draft_title)
            initial_tab = "title"
        elif draft_desc is not None:
            self._add_desc_template(initial_desc=draft_desc[0], initial_dynamic=draft_desc[1],
                                    initial_mentions=draft_mentions)
            initial_tab = "desc"

        self._switch_tab("desc" if initial_tab == "desc" else "title")

    # -- tabs ----------------------------------------------------------------

    def _switch_tab(self, key: str) -> None:
        self.tab_switch.setCurrentItem(key)
        self.stack.setCurrentWidget(self.desc_tab if key == "desc" else self.title_tab)

    def _build_title_tab(self) -> QWidget:
        tab = QWidget(self)
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 4, 0, 0)
        outer.setSpacing(10)

        self.auto_fill_check = CheckBox(_t("新建投稿或添加视频时自动套用默认标题模板"), tab)
        self.auto_fill_check.setChecked(self._prefs.auto_fill_title)
        outer.addWidget(self.auto_fill_check)
        outer.addWidget(caption("仅在标题为空或尚未手动修改时自动填入，不会覆盖你已输入的内容。", tab))

        split = QHBoxLayout()
        split.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(8)
        self.title_list = _styled_list(tab)
        self.title_list.setFixedWidth(210)
        self.title_list.currentRowChanged.connect(self._on_title_row_changed)
        left.addWidget(self.title_list, 1)
        self.add_title_btn = PushButton(FIF.ADD, _t("新建标题模板"), tab)
        self.add_title_btn.clicked.connect(lambda: self._add_title_template())
        left.addWidget(self.add_title_btn)
        split.addLayout(left)

        self.title_editor_host = QWidget(tab)
        right = QVBoxLayout(self.title_editor_host)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        right.addWidget(field_label("模板名称", self.title_editor_host))
        self.title_name_edit = LineEdit(self.title_editor_host)
        self.title_name_edit.setPlaceholderText(_t("例如：日文卡拉OK"))
        self.title_name_edit.textChanged.connect(self._on_title_fields_changed)
        right.addWidget(self.title_name_edit)

        right.addWidget(field_label("标题模板内容", self.title_editor_host))
        self.title_content_edit = LineEdit(self.title_editor_host)
        self.title_content_edit.setPlaceholderText(_t("例如：【KTV/Hi-Res】{filename}"))
        self.title_content_edit.textChanged.connect(self._on_title_fields_changed)
        right.addWidget(self.title_content_edit)

        right.addWidget(caption("点击插入变量：", self.title_editor_host))
        title_tokens_host = QWidget(self.title_editor_host)
        tokens = FlowLayout(title_tokens_host, needAni=False)
        tokens.setContentsMargins(0, 0, 0, 0)
        tokens.setHorizontalSpacing(6)
        tokens.setVerticalSpacing(6)
        for key, label in TITLE_PLACEHOLDERS:
            btn = _TokenButton(key, label, title_tokens_host)
            btn.clicked.connect(lambda _c=False, k=key: self._insert_into_line_edit(self.title_content_edit, f"{{{k}}}"))
            tokens.addWidget(btn)
        right.addWidget(title_tokens_host)

        self.title_preview_label = CaptionLabel(self.title_editor_host)
        self.title_preview_label.setWordWrap(True)
        themed(self.title_preview_label, lambda: f"color: {palette().text_secondary}; background: transparent;")
        right.addWidget(self.title_preview_label)

        right.addStretch(1)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.set_default_title_btn = PushButton(FIF.PIN, _t("设为默认"), self.title_editor_host)
        self.set_default_title_btn.clicked.connect(self._set_current_title_default)
        self.delete_title_btn = PushButton(FIF.DELETE, _t("删除"), self.title_editor_host)
        self.delete_title_btn.clicked.connect(self._delete_current_title)
        actions.addWidget(self.set_default_title_btn)
        actions.addWidget(self.delete_title_btn)
        actions.addStretch(1)
        right.addLayout(actions)

        self.title_empty_label = StrongBodyLabel(_t("点击左侧「新建标题模板」创建第一个模板"), tab)
        self.title_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        themed(self.title_empty_label, lambda: f"color: {palette().text_hint}; background: transparent;")

        right_stack_host = QVBoxLayout()
        right_stack_host.addWidget(self.title_editor_host, 1)
        right_stack_host.addWidget(self.title_empty_label, 1)
        split.addLayout(right_stack_host, 1)
        outer.addLayout(split, 1)
        return tab

    def _build_desc_tab(self) -> QWidget:
        tab = QWidget(self)
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 4, 0, 0)
        outer.setSpacing(10)

        outer.addWidget(caption("在简介与动态卡片点击「填入模板」即可一键套用默认模板，也可以从下拉菜单选择任意模板。", tab))

        split = QHBoxLayout()
        split.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(8)
        self.desc_list = _styled_list(tab)
        self.desc_list.setFixedWidth(210)
        self.desc_list.currentRowChanged.connect(self._on_desc_row_changed)
        left.addWidget(self.desc_list, 1)
        self.add_desc_btn = PushButton(FIF.ADD, _t("新建简介模板"), tab)
        self.add_desc_btn.clicked.connect(lambda: self._add_desc_template())
        left.addWidget(self.add_desc_btn)
        split.addLayout(left)

        self.desc_editor_host = QWidget(tab)
        right = QVBoxLayout(self.desc_editor_host)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        right.addWidget(field_label("模板名称", self.desc_editor_host))
        self.desc_name_edit = LineEdit(self.desc_editor_host)
        self.desc_name_edit.setPlaceholderText(_t("例如：卡拉OK通用简介"))
        self.desc_name_edit.textChanged.connect(self._on_desc_fields_changed)
        right.addWidget(self.desc_name_edit)

        desc_header = QHBoxLayout()
        desc_header.setContentsMargins(0, 0, 0, 0)
        desc_header.addWidget(field_label("简介模板", self.desc_editor_host))
        desc_header.addStretch(1)
        self.desc_mention_button = TransparentPushButton(FIF.PEOPLE, _t("@ 用户"), self.desc_editor_host)
        self.desc_mention_button.setToolTip(_t("在简介里 @ 其他 B 站用户：输入 @ 和名字后从列表中选择"))
        self.desc_mention_button.clicked.connect(lambda: self.desc_content_edit.begin_mention())
        desc_header.addWidget(self.desc_mention_button)
        right.addLayout(desc_header)
        self.desc_content_edit = MentionTextEdit(self.desc_editor_host)
        self.desc_content_edit.setMinimumHeight(110)
        self.desc_content_edit.setPlaceholderText(_t("例如：曲名：{title}\n制作工具：Lin-K Lyrics 凛K"))
        self.desc_content_edit.textChanged.connect(self._on_desc_fields_changed)
        self.desc_content_edit.mentionSearch.connect(self._on_mention_search)
        self.desc_content_edit.avatarsNeeded.connect(self._on_avatars_needed)
        self.desc_content_edit.knownMentionsChanged.connect(self._on_mention_picked)
        right.addWidget(self.desc_content_edit, 1)

        right.addWidget(field_label("粉丝动态模板", self.desc_editor_host))
        self.dynamic_content_edit = LineEdit(self.desc_editor_host)
        self.dynamic_content_edit.setPlaceholderText(_t("选填，例如：新投稿《{title}》来啦~"))
        self.dynamic_content_edit.textChanged.connect(self._on_desc_fields_changed)
        right.addWidget(self.dynamic_content_edit)

        self.desc_content_edit.installEventFilter(self)
        self.dynamic_content_edit.installEventFilter(self)
        self._last_desc_target = self.desc_content_edit

        right.addWidget(caption("点击插入变量：", self.desc_editor_host))
        desc_tokens_host = QWidget(self.desc_editor_host)
        tokens = FlowLayout(desc_tokens_host, needAni=False)
        tokens.setContentsMargins(0, 0, 0, 0)
        tokens.setHorizontalSpacing(6)
        tokens.setVerticalSpacing(6)
        for key, label in DESC_PLACEHOLDERS:
            btn = _TokenButton(key, label, desc_tokens_host)
            btn.clicked.connect(lambda _c=False, k=key: self._insert_desc_token(f"{{{k}}}"))
            tokens.addWidget(btn)
        right.addWidget(desc_tokens_host)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.set_default_desc_btn = PushButton(FIF.PIN, _t("设为默认"), self.desc_editor_host)
        self.set_default_desc_btn.clicked.connect(self._set_current_desc_default)
        self.delete_desc_btn = PushButton(FIF.DELETE, _t("删除"), self.desc_editor_host)
        self.delete_desc_btn.clicked.connect(self._delete_current_desc)
        actions.addWidget(self.set_default_desc_btn)
        actions.addWidget(self.delete_desc_btn)
        actions.addStretch(1)
        right.addLayout(actions)

        self.desc_empty_label = StrongBodyLabel(_t("点击左侧「新建简介模板」创建第一个模板"), tab)
        self.desc_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        themed(self.desc_empty_label, lambda: f"color: {palette().text_hint}; background: transparent;")

        right_stack_host = QVBoxLayout()
        right_stack_host.addWidget(self.desc_editor_host, 1)
        right_stack_host.addWidget(self.desc_empty_label, 1)
        split.addLayout(right_stack_host, 1)
        outer.addLayout(split, 1)
        return tab

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == event.Type.FocusIn and obj in (self.desc_content_edit, self.dynamic_content_edit):
            self._last_desc_target = obj
        return super().eventFilter(obj, event)

    # -- @ mentions ----------------------------------------------------------

    def _closed(self, _code: int = 0) -> None:
        self._alive = False
        self.desc_content_edit.close_popup()

    def _on_mention_search(self, keyword: str) -> None:
        if self._search_mentions is None or self._run is None:
            return
        search = self._search_mentions

        def done(users: list) -> None:
            if self._alive:
                self.desc_content_edit.show_mention_results(keyword, users)

        self._run(lambda _log: search(keyword), done, lambda _message: None)

    def _on_avatars_needed(self, users: list) -> None:
        if self._fetch_avatars is None or self._run is None:
            return
        fetch = self._fetch_avatars

        def done(faces: dict[str, bytes]) -> None:
            if self._alive:
                self.desc_content_edit.set_avatars(faces)

        self._run(lambda _log: fetch(users), done, lambda _message: None)

    def _on_mention_picked(self) -> None:
        # Picked here, the user also links in the post page's description from now on.
        self._prefs.remember_mentions(self.desc_content_edit.mentions())
        self._on_desc_fields_changed()

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _insert_into_line_edit(edit: LineEdit, text: str) -> None:
        edit.insert(text)
        edit.setFocus()

    def _insert_desc_token(self, text: str) -> None:
        target = self._last_desc_target
        if target is self.dynamic_content_edit:
            self.dynamic_content_edit.insert(text)
            self.dynamic_content_edit.setFocus()
        else:
            self.desc_content_edit.insertPlainText(text)
            self.desc_content_edit.setFocus()

    def _title_item_label(self, item: TitleTemplate) -> str:
        name = item.name.strip() or _t("未命名模板")
        if item.id == self._prefs.default_title_template_id:
            return f"{name} · {_t('默认')}"
        return name

    def _desc_item_label(self, item: DescTemplate) -> str:
        name = item.name.strip() or _t("未命名模板")
        if item.id == self._prefs.default_desc_template_id:
            return f"{name} · {_t('默认')}"
        return name

    # -- title templates list & editor ---------------------------------------

    def _refresh_title_list(self, select_index: int | None = None) -> None:
        self._prefs.normalize()
        prev = self.title_list.currentRow() if select_index is None else select_index
        self.title_list.blockSignals(True)
        self.title_list.clear()
        for item in self._prefs.title_templates:
            self.title_list.addItem(QListWidgetItem(self._title_item_label(item)))
        self.title_list.blockSignals(False)
        count = len(self._prefs.title_templates)
        if count:
            row = max(0, min(prev if prev >= 0 else 0, count - 1))
            self.title_list.setCurrentRow(row)
            self._on_title_row_changed(row)
        else:
            self._on_title_row_changed(-1)

    def _on_title_row_changed(self, row: int) -> None:
        has_item = 0 <= row < len(self._prefs.title_templates)
        self.title_editor_host.setVisible(has_item)
        self.title_empty_label.setVisible(not has_item)
        if not has_item:
            return
        item = self._prefs.title_templates[row]
        self._syncing_title = True
        try:
            self.title_name_edit.setText(item.name)
            self.title_content_edit.setText(item.template)
        finally:
            self._syncing_title = False
        self._refresh_title_editor_state(item)

    def _on_title_fields_changed(self) -> None:
        if self._syncing_title:
            return
        row = self.title_list.currentRow()
        if not (0 <= row < len(self._prefs.title_templates)):
            return
        item = self._prefs.title_templates[row]
        item.name = self.title_name_edit.text()
        item.template = self.title_content_edit.text()
        list_item = self.title_list.item(row)
        if list_item is not None:
            list_item.setText(self._title_item_label(item))
        self._refresh_title_editor_state(item)

    def _refresh_title_editor_state(self, item: TitleTemplate) -> None:
        preview = render_template(
            item.template,
            {"filename": self._sample_filename, "date": today_date_text()},
        )[:TITLE_MAX_LENGTH]
        self.title_preview_label.setText(_t("预览：{text}", text=preview) if preview else _t("预览："))
        is_default = item.id == self._prefs.default_title_template_id
        self.set_default_title_btn.setEnabled(not is_default)
        self.set_default_title_btn.setText(_t("当前默认") if is_default else _t("设为默认"))

    def _add_title_template(self, *, initial_content: str = "") -> None:
        index = len(self._prefs.title_templates) + 1
        item = TitleTemplate(
            id=_new_id(),
            name=_t("标题模板 {index}", index=index),
            template=initial_content,
        )
        self._prefs.title_templates.append(item)
        if not self._prefs.default_title_template_id:
            self._prefs.default_title_template_id = item.id
        self._refresh_title_list(len(self._prefs.title_templates) - 1)
        if initial_content:
            self.title_name_edit.selectAll()
            self.title_name_edit.setFocus()
        else:
            self.title_content_edit.setFocus()

    def _set_current_title_default(self) -> None:
        row = self.title_list.currentRow()
        if 0 <= row < len(self._prefs.title_templates):
            self._prefs.default_title_template_id = self._prefs.title_templates[row].id
            self._refresh_title_list(row)

    def _delete_current_title(self) -> None:
        row = self.title_list.currentRow()
        if 0 <= row < len(self._prefs.title_templates):
            del self._prefs.title_templates[row]
            self._refresh_title_list(min(row, len(self._prefs.title_templates) - 1))

    # -- desc templates list & editor ----------------------------------------

    def _refresh_desc_list(self, select_index: int | None = None) -> None:
        self._prefs.normalize()
        prev = self.desc_list.currentRow() if select_index is None else select_index
        self.desc_list.blockSignals(True)
        self.desc_list.clear()
        for item in self._prefs.desc_templates:
            self.desc_list.addItem(QListWidgetItem(self._desc_item_label(item)))
        self.desc_list.blockSignals(False)
        count = len(self._prefs.desc_templates)
        if count:
            row = max(0, min(prev if prev >= 0 else 0, count - 1))
            self.desc_list.setCurrentRow(row)
            self._on_desc_row_changed(row)
        else:
            self._on_desc_row_changed(-1)

    def _on_desc_row_changed(self, row: int) -> None:
        has_item = 0 <= row < len(self._prefs.desc_templates)
        self.desc_editor_host.setVisible(has_item)
        self.desc_empty_label.setVisible(not has_item)
        if not has_item:
            return
        item = self._prefs.desc_templates[row]
        self._syncing_desc = True
        try:
            self.desc_name_edit.setText(item.name)
            self.desc_content_edit.set_known_mentions({**self._prefs.known_mentions, **item.mentions})
            self.desc_content_edit.setPlainText(item.desc)
            self.dynamic_content_edit.setText(item.dynamic)
        finally:
            self._syncing_desc = False
        self._refresh_desc_editor_state(item)

    def _on_desc_fields_changed(self) -> None:
        if self._syncing_desc:
            return
        row = self.desc_list.currentRow()
        if not (0 <= row < len(self._prefs.desc_templates)):
            return
        item = self._prefs.desc_templates[row]
        item.name = self.desc_name_edit.text()
        item.desc = self.desc_content_edit.toPlainText()
        item.mentions = self.desc_content_edit.mentions()
        item.dynamic = self.dynamic_content_edit.text()
        list_item = self.desc_list.item(row)
        if list_item is not None:
            list_item.setText(self._desc_item_label(item))
        self._refresh_desc_editor_state(item)

    def _refresh_desc_editor_state(self, item: DescTemplate) -> None:
        is_default = item.id == self._prefs.default_desc_template_id
        self.set_default_desc_btn.setEnabled(not is_default)
        self.set_default_desc_btn.setText(_t("当前默认") if is_default else _t("设为默认"))

    def _add_desc_template(self, *, initial_desc: str = "", initial_dynamic: str = "",
                           initial_mentions: Mapping[str, str] | None = None) -> None:
        index = len(self._prefs.desc_templates) + 1
        item = DescTemplate(
            id=_new_id(),
            name=_t("简介模板 {index}", index=index),
            desc=initial_desc,
            dynamic=initial_dynamic,
            mentions=dict(initial_mentions or {}),
        )
        self._prefs.desc_templates.append(item)
        if not self._prefs.default_desc_template_id:
            self._prefs.default_desc_template_id = item.id
        self._refresh_desc_list(len(self._prefs.desc_templates) - 1)
        if initial_desc or initial_dynamic:
            self.desc_name_edit.selectAll()
            self.desc_name_edit.setFocus()
        else:
            self.desc_content_edit.setFocus()

    def _set_current_desc_default(self) -> None:
        row = self.desc_list.currentRow()
        if 0 <= row < len(self._prefs.desc_templates):
            self._prefs.default_desc_template_id = self._prefs.desc_templates[row].id
            self._refresh_desc_list(row)

    def _delete_current_desc(self) -> None:
        row = self.desc_list.currentRow()
        if 0 <= row < len(self._prefs.desc_templates):
            del self._prefs.desc_templates[row]
            self._refresh_desc_list(min(row, len(self._prefs.desc_templates) - 1))

    # -- accept --------------------------------------------------------------

    def _accept(self) -> None:
        for index, item in enumerate(self._prefs.title_templates):
            item.name = item.name.strip() or _t("标题模板 {index}", index=index + 1)
            if not item.template.strip():
                self._switch_tab("title")
                self.title_list.setCurrentRow(index)
                show_fluent_info(self, _t("请填写标题模板「{name}」的内容。", name=item.name))
                return
        for index, item in enumerate(self._prefs.desc_templates):
            item.name = item.name.strip() or _t("简介模板 {index}", index=index + 1)
            if not item.desc.strip() and not item.dynamic.strip():
                self._switch_tab("desc")
                self.desc_list.setCurrentRow(index)
                show_fluent_info(self, _t("请填写模板「{name}」的简介或动态内容。", name=item.name))
                return
        self._prefs.auto_fill_title = self.auto_fill_check.isChecked()
        self._prefs.normalize()
        self.result_prefs = copy.deepcopy(self._prefs)
        self.accept()
