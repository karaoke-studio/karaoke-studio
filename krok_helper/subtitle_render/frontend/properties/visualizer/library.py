"""Saving, sharing and choosing spectrum styles."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QIODevice, QSaveFile
from PyQt6.QtWidgets import QFileDialog
from qfluentwidgets import Action, RoundMenu

from ....domain.visualizer_elements import COLOR_FIELDS, spectrum_style_of
from ....settings.spectrum_styles import SpectrumStyle, SpectrumStyles
from ...dialogs.fluent_dialogs import fluent_error, fluent_get_text, fluent_question
from ..controls.widgets import style_pills
from ..text import t
from ..titles.settings import small_button
from .styles import BUILT_IN, StyleEntry


class SpectrumLibrary:
    def __init__(self, board):
        self.board = board
        self.store = SpectrumStyles()
        self.saved = []
        self.last_choice = ""
        card = board.style_card
        header = card.header.parentWidget()
        self.save_button = small_button("存为样式…", self.save, header)
        self.import_button = small_button("导入…", self.import_style, header)
        self.export_button = small_button("导出…", self.export_current, header)
        for button in (self.save_button, self.import_button, self.export_button):
            card.header_layout.addWidget(button)
        style_pills(header)
        board.styles.menuRequested.connect(self.menu)

    def refresh(self):
        try:
            self._show(self.store.load())
        except OSError:
            fluent_error(self.board, t("读取频谱样式失败"), t("无法读取设置文件。"))

    def _show(self, saved):
        if self.saved != saved:
            self.saved = saved
            self.board.styles.set_entries([*BUILT_IN, *(
                StyleEntry("user:" + item.name, item.values, item.name) for item in saved)])
        self.board.styles.set_chosen(self.board._chosen_style())

    def chosen(self):
        elements = self.board.elements
        matches = ["user:" + item.name for item in self.saved
                   if all(getattr(elements.spectrum, key) == value for key, value in item.values.items()
                          if not (elements.follow_background and key in COLOR_FIELDS))]
        builtin = spectrum_style_of(elements.spectrum)
        if self.last_choice in (*matches, builtin) and self.last_choice:
            return self.last_choice
        return matches[0] if matches else builtin

    def _update(self, name, item):
        try:
            saved = self.store.update(name, item)
        except OSError:
            fluent_error(self.board, t("保存频谱样式失败"), t("无法写入设置文件。"))
            return
        self.last_choice = "user:" + name if item else ""
        self._show(saved)

    def _put(self, item):
        self.refresh()
        if any(old.name == item.name for old in self.saved) and not fluent_question(
                self.board, t("替换频谱样式"), t("已存在「{name}」，要替换这个样式吗？", name=item.name),
                default_cancel=True):
            return
        self._update(item.name, item)

    def save(self):
        name, accepted = fluent_get_text(self.board, t("存为频谱样式"), t("样式名称"))
        if not accepted or not name.strip():
            return
        try:
            item = SpectrumStyle.capture(name, self.board.elements.spectrum)
        except ValueError:
            fluent_error(self.board, t("保存频谱样式失败"), t("请输入不超过 120 个字符的单行名称。"))
            return
        self._put(item)

    def delete(self, name):
        if fluent_question(self.board, t("删除频谱样式"),
                           t("确定删除「{name}」吗？已使用它的工程不受影响。", name=name), default_cancel=True):
            self._update(name, None)

    def menu(self, entry, pos):
        menu = RoundMenu(parent=self.board)
        menu.addAction(Action(t("导出…"), triggered=lambda: self.export(SpectrumStyle(entry.name, entry.values))))
        menu.addAction(Action(t("删除样式"), triggered=lambda: self.delete(entry.name)))
        menu.closedSignal.connect(menu.deleteLater)
        menu.exec(pos)

    def import_style(self):
        path, _ = QFileDialog.getOpenFileName(self.board, t("导入频谱样式"), "", t("频谱样式 (*.json)"))
        if not path:
            return
        try:
            item = SpectrumStyle.load_file(Path(path))
        except (OSError, ValueError, RecursionError):
            fluent_error(self.board, t("导入频谱样式失败"), t("请选择由此应用导出的频谱样式文件。"))
            return
        self._put(item)

    def export_current(self):
        key = self.chosen()
        name = next((card.entry.label for card in self.board.styles.cards if card.entry.key == key), t("自定义"))
        self.export(SpectrumStyle.capture(name, self.board.elements.spectrum))

    def export(self, item):
        path, _ = QFileDialog.getSaveFileName(self.board, t("导出频谱样式"), "spectrum.json", t("频谱样式 (*.json)"))
        if not path:
            return
        file = QSaveFile(path)
        data = item.encode()
        if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
            fluent_error(self.board, t("导出频谱样式失败"), t("无法写入文件「{path}」。", path=path))
