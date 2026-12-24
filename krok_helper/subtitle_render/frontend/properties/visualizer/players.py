"""播放器场景选择器。小图直接用当前工程的背景、封面和歌名预览。"""
from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QLabel
from qfluentwidgets import FluentIcon as FIF

from ....domain.player_scenes import PLAYER_GROUPS, PLAYER_SCENES
from ..controls.effect_fields import EffectSection
from ..controls.widgets import PillSelector, style_pills
from ..text import bind, icon_tip
from ..titles.settings import small_button, tool_button
from .styles import STYLE_NAMES, StyleEntry, StyleStrip


class PlayerGallery(EffectSection):
    picked = pyqtSignal(str)
    opened = pyqtSignal()
    removeRequested = pyqtSignal(object)
    restoreRequested = pyqtSignal()

    def __init__(self, parent):
        super().__init__("播放器场景", parent)
        self._chosen = ""
        self._opened: bool | None = None  # As the user left it; ``None`` follows the room on the page.
        self._roomy = False
        header = self.header.parentWidget()
        self.back = tool_button(FIF.LEFT_ARROW, "上一个场景", lambda: self._step(-1), header)
        self.forward = tool_button(FIF.RIGHT_ARROW, "下一个场景", lambda: self._step(1), header)
        self.toggle = tool_button(FIF.CHEVRON_DOWN_MED, "展开场景", self._toggle, header)
        self.header_layout.setSpacing(4)
        for button in (self.back, self.forward, self.toggle):
            self.header_layout.addWidget(button)
        self.groups = PillSelector((("all", "全部"), ("classic", "经典"), ("device", "设备"),
                                    ("art", "创意"), ("user", "我的")), self)
        self.entries = [StyleEntry(key, {}) for key in PLAYER_SCENES]
        self.strip = StyleStrip(self, entries=self.entries, remove=self.removeRequested.emit)
        self.empty = QLabel(self)
        self.empty.hide()
        self.restore = small_button("恢复内置场景", self.restoreRequested.emit, self)
        style_pills(self.restore)
        self.restore.hide()
        self.content_layout.setContentsMargins(12, 4, 12, 10)
        self.content_layout.setSpacing(6)
        for widget in (self.groups, self.strip, self.empty, self.restore):
            self.content_layout.addWidget(widget)
        self.groups.changed.connect(self.select_group)
        self.strip.picked.connect(lambda entry: self.picked.emit(entry.key))
        bind(self.strip.setToolTip, "保留当前歌曲和封面。右键点击自定义场景可导出或删除。")

    def set_entries(self, entries, hidden: bool) -> None:
        self.entries = entries
        self.restore.setVisible(hidden)
        self.select_group(self.groups.current())

    def select_group(self, key: str) -> None:
        self.groups.set_current(key)
        entries = [entry for entry in self.entries if key == "all" or entry.key in PLAYER_GROUPS.get(key, ())
                   or (key == "user" and entry.name)]
        if entries != [card.entry for card in self.strip.cards]:
            self.strip.set_entries(entries)
            self.strip.set_chosen(self._chosen)
        self.back.setEnabled(bool(entries))
        self.forward.setEnabled(bool(entries))
        self.empty.setVisible(not entries)
        if not entries:
            bind(self.empty.setText, "还没有保存的场景" if key == "user" else "该分类暂无场景")

    def _step(self, direction: int) -> None:
        keys = [card.entry.key for card in self.strip.cards]
        if not keys:
            return
        origin = keys.index(self._chosen) if self._chosen in keys else (-1 if direction > 0 else 0)
        self.picked.emit(keys[(origin + direction) % len(keys)])

    @property
    def expanded(self) -> bool:
        return self._roomy if self._opened is None else self._opened

    def expand(self) -> None:
        if not self.expanded and not self.toggle.isHidden():
            self._toggle()

    def set_roomy(self, roomy: bool) -> None:
        """Beside the settings the scenes push nothing down, so they are open unless the user closes them."""
        if roomy != self._roomy:
            self._roomy = roomy
            if self._opened is None and not self.toggle.isHidden():
                self._follow_state()

    def _toggle(self) -> None:
        self._opened = not self.expanded
        self._follow_state()

    def _follow_state(self) -> None:
        self._show_strip(True)
        if self.expanded:
            self.opened.emit()

    def _show_strip(self, enabled: bool) -> None:
        self.content_layout.parentWidget().setVisible(not enabled or self.expanded)
        self.toggle.setIcon(FIF.UP if self.expanded else FIF.CHEVRON_DOWN_MED)
        icon_tip(self.toggle, "收起场景" if self.expanded else "展开场景")

    def show_choice(self, key: str, aspect: float, enabled: bool) -> None:
        self._chosen = key if enabled else ""
        self.strip.set_aspect(aspect)
        self.strip.set_chosen(self._chosen)
        if key.startswith("user:"):
            bind(self.note.setText, "{name}", name=key[5:])
        else:
            bind(self.note.setText, STYLE_NAMES.get(key, "自定义布局"))
        self.note.setVisible(enabled)
        for button in (self.back, self.forward, self.toggle):
            button.setVisible(enabled)
        if not enabled:
            self._opened = None
        self._show_strip(enabled)


__all__ = ["PlayerGallery"]
