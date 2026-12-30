"""Saved player scenes and spectrum styles. Importing never applies a style until the user picks it."""
from __future__ import annotations

from dataclasses import replace
from filecmp import cmp
from itertools import count
from pathlib import Path

from PyQt6.QtCore import QFile, QIODevice, QSaveFile, QTimer
from PyQt6.QtGui import QImageReader
from PyQt6.QtWidgets import QFileDialog
from qfluentwidgets import Action, FluentIcon as FIF, RoundMenu

from ....domain.player_scenes import PLAYER_SCENES, player_scene_of
from ....domain.visualizer_elements import COLOR_FIELDS, spectrum_style_of
from ....settings.player_styles import PlayerStyle, PlayerStyles
from ....settings.spectrum_styles import SpectrumStyle, SpectrumStyles
from ...dialogs.fluent_dialogs import fluent_error, fluent_get_text, fluent_question
from ..text import bind, t
from ..titles.settings import tool_button
from .colors import FOLLOWING
from .styles import BUILT_IN, StyleEntry


def _menu_action(text, callback):
    # RoundMenu closes before it triggers the action. Let its mouse event finish
    # before a modal dialog starts a nested event loop and deletes the menu.
    return Action(t(text), triggered=lambda: QTimer.singleShot(0, callback))


def _copy_artwork(source: Path, folder: Path) -> Path:
    """Share only picture files. Never overwrite a neighbor with the same name."""
    if (source.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp") or
            not source.is_file() or not QImageReader(str(source)).canRead()):
        raise OSError(str(source))
    for index in count(1):
        name = source.name if index == 1 else f"{source.stem} ({index}){source.suffix}"
        target = folder / name
        if target.is_symlink():
            continue
        if target.exists():
            if target.is_file() and (target.samefile(source) or cmp(target, source, shallow=False)):
                return target
            continue
        if not QFile.copy(str(source), str(target)):
            raise OSError(str(target))
        return target


def _shared_player(item: PlayerStyle, folder: Path) -> PlayerStyle:
    files = {}
    images = []
    for image in item.elements.images:
        if image.path not in files:
            files[image.path] = str(_copy_artwork(Path(image.path), folder))
        images.append(replace(image, path=files[image.path]))
    return replace(item, elements=replace(item.elements, images=tuple(images)))


class _Library:
    def _tools(self, card, save, load, export, *, before_toggle=False):
        header = card.header.parentWidget()
        self.save_button = tool_button(FIF.SAVE, save, self.save, header)
        self.import_button = tool_button(FIF.FOLDER, load, self.import_style, header)
        self.export_button = tool_button(FIF.SHARE, export, self.export_current, header)
        card.header_layout.setSpacing(4)
        for button in (self.save_button, self.import_button, self.export_button):
            card.header_layout.insertWidget(card.header_layout.count() - int(before_toggle), button)
        self.strip.menuRequested.connect(self.menu)

    def message(self, source: str):
        return t(source.format(kind=self.title))

    def refresh(self):
        try:
            self._show(self.store.load())
        except OSError:
            fluent_error(self.board, self.message("读取{kind}失败"), t("无法读取设置文件。"))

    def _update(self, name, item):
        try:
            saved = self.store.update(name, item)
            self.last_choice = "user:" + name if item else ""
            self._show(saved)
        except OSError:
            fluent_error(self.board, self.message("保存{kind}失败"), t("无法写入设置文件。"))

    def _put(self, item):
        self.refresh()
        if any(old.name == item.name for old in self.saved) and not fluent_question(
                self.board, self.message("替换{kind}"), t("已存在「{name}」，要替换这个样式吗？", name=item.name),
                default_cancel=True):
            return
        self._update(item.name, item)

    def save(self):
        self.board.flush()
        name, accepted = fluent_get_text(self.board, self.message("存为{kind}"), t("样式名称"))
        if not accepted or not name.strip():
            return
        try:
            item = self.capture(name)
        except ValueError:
            fluent_error(self.board, self.message("保存{kind}失败"), t("请输入不超过 120 个字符的单行名称。"))
            return
        self._put(item)

    def delete(self, name):
        if fluent_question(self.board, self.message("删除{kind}"),
                           t("确定删除「{name}」吗？已使用它的工程不受影响。", name=name), default_cancel=True):
            self._update(name, None)

    def menu(self, entry, pos):
        item = next((item for item in self.saved if item.name == entry.name), None)
        if item is None:
            return
        menu = RoundMenu(parent=self.board)
        menu.addAction(_menu_action("导出…", lambda: self.export(item)))
        menu.addAction(_menu_action("删除样式", lambda: self.delete(entry.name)))
        menu.closedSignal.connect(menu.deleteLater)
        menu.exec(pos)

    def import_style(self):
        path, _ = QFileDialog.getOpenFileName(self.board, self.message("导入{kind}"), "", self.message("{kind} (*.json)"))
        if not path:
            return
        try:
            item = self.item.load_file(Path(path))
        except (OSError, ValueError, OverflowError, RecursionError):
            fluent_error(self.board, self.message("导入{kind}失败"), self.message("请选择由此应用导出的{kind}文件。"))
            return
        self._put(item)

    def export_current(self):
        self.board.flush()
        key = self.chosen()
        name = self._export_name(key)
        self.export(self.capture(name))

    def _export_name(self, key):
        return next((card.entry.label for card in self.strip.cards if card.entry.key == key), t("自定义"))

    def export(self, item):
        path, _ = QFileDialog.getSaveFileName(self.board, self.message("导出{kind}"), self.filename, self.message("{kind} (*.json)"))
        if not path:
            return
        file = QSaveFile(path)
        if isinstance(item, PlayerStyle) and item.elements.images:
            try:
                item = _shared_player(item, Path(path).parent)
            except (OSError, ValueError) as exc:
                fluent_error(self.board, self.message("导出{kind}失败"), t("无法复制图层图片：{path}", path=str(exc)))
                return
        data = item.encode()
        if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
            fluent_error(self.board, self.message("导出{kind}失败"), t("无法写入文件「{path}」。", path=path))


class SpectrumLibrary(_Library):
    item = SpectrumStyle
    filename = "spectrum.json"
    title = "频谱样式"

    def capture(self, name):
        return SpectrumStyle.capture(name, self.board.elements.spectrum)

    def __init__(self, board):
        self.board = board
        self.store = SpectrumStyles()
        self.saved = []
        self.last_choice = ""
        self.strip = board.styles
        self._tools(board.style_card, "存为频谱样式", "导入频谱样式", "导出频谱样式")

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


class PlayerLibrary(_Library):
    item = PlayerStyle
    filename = "player.json"
    title = "播放器场景"

    def __init__(self, board):
        self.board = board
        self.store = PlayerStyles()
        self.saved = []
        self.last_choice = ""
        self.strip = board.players.strip
        board.players.removeRequested.connect(self.remove)
        board.players.restoreRequested.connect(lambda: self._hide(None))
        self._tools(board.players, "保存播放器场景", "导入播放器场景", "导出播放器场景", before_toggle=True)
        bind(self.export_button.setToolTip, "导出播放器场景。图层图片会复制到 JSON 所在目录，分享时请一起发送。")

    def capture(self, name):
        return PlayerStyle.capture(name, self.board.config, self.board._aspect(), self.board._host._style)

    def _export_name(self, key):
        return next((entry.label for entry in self.board.players.entries if entry.key == key), t("自定义"))

    def menu(self, entry, pos):
        if entry.name:
            return super().menu(entry, pos)
        menu = RoundMenu(parent=self.board)
        menu.addAction(_menu_action("移除内置场景", lambda: self.remove(entry)))
        menu.closedSignal.connect(menu.deleteLater)
        menu.exec(pos)

    def remove(self, entry):
        if entry.name:
            self.delete(entry.name)
        elif fluent_question(self.board, t("移除内置场景"),
                             t("从列表移除「{name}」吗？可随时恢复，已使用它的工程不受影响。", name=entry.label),
                             default_cancel=True):
            self._hide(entry.key)

    def _hide(self, key):
        try:
            self.store.hide(key)
        except OSError:
            fluent_error(self.board, self.message("保存{kind}失败"), t("无法写入设置文件。"))
            return
        self.refresh()
        if key is None:
            self.board.players.select_group("all")

    def _show(self, saved):
        hidden = self.store.hidden()
        changed = self.saved != saved
        self.saved = saved
        entries = [StyleEntry(key, {}) for key in PLAYER_SCENES if key not in hidden]
        entries.extend(StyleEntry("user:" + item.name, {}, item.name) for item in saved)
        self.board.players.set_entries(entries, bool(hidden))
        if changed:
            self.strip.refresh()  # A saved scene may have been replaced under the same name.
        self.sync()

    def _update(self, name, item):
        super()._update(name, item)
        if item and self.last_choice == "user:" + name:
            self.board.players.select_group("user")
            self.board.players.expand()

    def resolve(self, key):
        if not key.startswith("user:"):
            return None
        return next((item for item in self.saved if item.name == key[5:]), None)

    def applied(self, item):
        return item.apply(self.board.config, self.board._aspect(), self.board._host._style)

    def chosen(self):
        config = self.board.config
        builtin = player_scene_of(config.elements, self.board._aspect())
        if builtin and self.last_choice == builtin:
            return builtin
        for item in sorted(self.saved, key=lambda v: self.last_choice != "user:" + v.name):
            wanted = self.applied(item)
            parts = wanted.elements
            if parts.follow_background:
                # Automatic colors belong to the destination background.
                for name, fields in FOLLOWING.items():
                    colors = {key: getattr(getattr(config.elements, name), key) for key in fields}
                    parts = replace(parts, **{name: replace(getattr(parts, name), **colors)})
            if replace(wanted, elements=parts) == config:
                return "user:" + item.name
        return builtin

    def sync(self):
        board = self.board
        self.save_button.setEnabled(board.config.enabled)
        self.export_button.setEnabled(board.config.enabled)
        board.players.show_choice(self.chosen(), board._aspect(), board.config.enabled)
