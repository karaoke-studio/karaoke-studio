"""Hi-Res 音轨设置。界面用音源路径保持编辑状态，导出时冻结为有序列表。"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple, Sequence

from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtWidgets import QButtonGroup, QGridLayout, QHBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel, CaptionLabel, FluentIcon as FIF, LineEdit, RadioButton, TransparentToolButton,
)

from krok_helper.localization import (
    add_choice, bind_text, bound_widget, localized_processing_message, refresh_bound_text, tr,
)
from krok_helper.pipeline import MULTI_FORMATS, AudioTrack, suggested_track_titles
from krok_helper.qfluent_compat import ModelessDialog, dialog_actions, dialog_layout, vertical_scroll_area
from krok_helper.settings import AppSettings
from krok_helper.theme_workbench import style_inset_edit, style_primary_button
from krok_helper.ui_kit import ElidedLabel, StyledComboBox
from krok_helper.ui_motion import ActionButton, PrimaryActionButton


class TrackControls(QWidget):
    modeChanged = pyqtSignal(bool)

    def __init__(self, settings: AppSettings, parent: QWidget) -> None:
        super().__init__(parent)
        self._sources: tuple[Path | None, ...] = (None,)
        self._order: list[Path] = []
        self._names: dict[Path, str] = {}
        self._suggested: dict[Path, str] = {}
        self._preferred_slot = settings.hires_default_track
        self.editor: TrackEditor | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(bound_widget(BodyLabel("导出方式", self), "HiRes"))
        self.mode = StyledComboBox(self)
        bind_text(self.mode.setAccessibleName, "HiRes", "导出方式")
        add_choice(self.mode, "HiRes", "分别导出", userData="separate")
        add_choice(self.mode, "HiRes", "多音轨 MKV", userData="mkv")
        add_choice(self.mode, "HiRes", "多音轨 MP4", userData="mp4")
        if settings.hires_multi_track:
            self.mode.setCurrentIndex(self.mode.findData(settings.hires_multi_format))
        self.default_label = bound_widget(BodyLabel("默认音轨", self), "HiRes")
        self.default_combo = StyledComboBox(self)
        self.default_combo.setFixedWidth(174)
        bind_text(self.default_combo.setAccessibleName, "HiRes", "默认音轨")
        self.edit_button = ActionButton(FIF.MIX_VOLUMES, "", self)
        for widget in (self.mode, self.default_label, self.default_combo, self.edit_button):
            layout.addWidget(widget)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.default_combo.currentIndexChanged.connect(self._select_default)
        self.edit_button.clicked.connect(self._open_editor)
        self._mode_changed()

    @property
    def multi(self) -> bool:
        return self.mode.currentData() in MULTI_FORMATS

    @property
    def multi_format(self) -> str:
        return self.mode.currentData() if self.multi else "mkv"

    def collect_settings(self, settings: AppSettings) -> None:
        settings.hires_multi_track = self.multi
        settings.hires_multi_format = self.multi_format
        settings.hires_default_track = self._preferred_slot

    def _mode_changed(self) -> None:
        for widget in (self.default_label, self.default_combo, self.edit_button):
            widget.setVisible(self.multi)
        if not self.multi and self.editor is not None:
            self.editor.close()
        self._refresh_choices()
        self.modeChanged.emit(self.multi)

    def set_sources(self, vocal: Path | None, backing: Sequence[Path]) -> None:
        previous = self._sources
        self._sources = (vocal, *backing)
        # 删除前面的伴奏时，让默认轨跟着文件移动。切换作品只保留角色和序号。
        if self._preferred_slot < len(previous):
            selected = previous[self._preferred_slot]
            if selected is not None and selected in self._sources:
                self._preferred_slot = self._sources.index(selected)
        paths = [path for path in self._sources if path is not None]
        self._names = {path: name for path, name in self._names.items() if path in paths}
        self._order = [path for path in self._order if path in paths]
        for path in paths:
            if path not in self._order:
                self._order.insert(0 if path == vocal else len(self._order), path)
        self._refresh_choices()
        if self.editor is not None:
            if self._order:
                self.editor.sync_rows()
            else:
                self.editor.close()

    @property
    def default_path(self) -> Path | None:
        if self._preferred_slot < len(self._sources):
            path = self._sources[self._preferred_slot]
            if path is not None:
                return path
        return next((path for path in self._sources if path is not None), None)

    def tracks(self) -> tuple[AudioTrack, ...]:
        default = self.default_path
        return tuple(
            AudioTrack(path, self._names.get(path) or self._suggested[path], path == default)
            for path in self._order
        )

    def _refresh_choices(self) -> None:
        vocal, *backing = self._sources
        self._suggested = {
            path: str(localized_processing_message(title))
            for path, title in suggested_track_titles(vocal, backing).items()
        }
        combo = self.default_combo
        with QSignalBlocker(combo):
            combo.clear()
            combo.setToolTip("")
            for index, track in enumerate(self.tracks()):
                text = combo.fontMetrics().elidedText(
                    track.title, Qt.TextElideMode.ElideMiddle, combo.width() - 56,
                )
                combo.addItem(f"{index + 1}. {text}", userData=track.path)
                if track.is_default:
                    combo.setCurrentIndex(index)
                    combo.setToolTip(track.title)
        combo.setEnabled(bool(self._order))
        self.edit_button.setEnabled(bool(self._order))
        self.edit_button.setText(tr("HiRes", "音轨设置（{count}）").format(count=len(self._order)))

    def _select_default(self, index: int) -> None:
        if index >= 0:
            path = self.default_combo.itemData(index)
            self._preferred_slot = self._sources.index(path)
            self.default_combo.setToolTip(self._names.get(path) or self._suggested[path])
            if self.editor is not None:
                self.editor.select(path)

    def _open_editor(self) -> None:
        if self.editor is None:
            self.editor = TrackEditor(self)
            self.editor.finished.connect(self._dispose_editor)
        self.editor.show()
        self.editor.raise_()
        self.editor.activateWindow()

    def _dispose_editor(self) -> None:
        self.editor.deleteLater()
        self.editor = None

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)
        self._refresh_choices()
        if self.editor is not None:
            self.editor.refresh_names()


class _TrackRow(NamedTuple):
    radio: RadioButton
    name: LineEdit
    source: ElidedLabel
    up: TransparentToolButton
    down: TransparentToolButton


class TrackEditor(ModelessDialog):
    """编辑直接作用于当前素材。移动行和切换语言均保留正在输入的文字。"""

    def __init__(self, controls: TrackControls) -> None:
        super().__init__(controls)
        self.controls = controls
        bind_text(self.setWindowTitle, "HiRes", "音轨设置")
        layout = dialog_layout(self, heading=True)
        hint = bound_widget(BodyLabel(
            "修改立即生效。留空时使用推荐名称。MKV 会附上实际 FLAC 规格，MP4 只显示音轨名称。", self
        ), "HiRes")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.scroll = vertical_scroll_area(self)
        content = QWidget()
        self.grid = QGridLayout(content)
        self.grid.setContentsMargins(2, 4, 14, 8)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(10)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setMinimumWidth(590)
        self.grid.setColumnStretch(1, 1)
        self.grid.setColumnStretch(2, 1)
        for column, title in enumerate(("默认", "音轨名称", "来源文件", "顺序")):
            self.grid.addWidget(bound_widget(CaptionLabel(title, content), "HiRes"), 0, column,
                                1, 2 if column == 3 else 1)
        self.scroll.setWidget(content)
        layout.addWidget(self.scroll, 1)
        done = bound_widget(PrimaryActionButton("完成", self), "HiRes")
        style_primary_button(done)
        done.clicked.connect(self.accept)
        layout.addLayout(dialog_actions(done))
        self.group = QButtonGroup(self)
        self.rows: dict[Path, _TrackRow] = {}
        self.sync_rows()
        self.resize(760, min(580, max(300, 216 + len(self.rows) * 46)))

    def _make_row(self, path: Path) -> _TrackRow:
        radio = RadioButton(self)
        self.group.addButton(radio)
        bind_text(radio.setAccessibleName, "HiRes", "将 {name} 设为默认音轨", name=path.name)
        radio.clicked.connect(lambda: self.controls.default_combo.setCurrentIndex(
            self.controls._order.index(path)
        ))
        edit = LineEdit(self)
        style_inset_edit(edit)
        bind_text(edit.setAccessibleName, "HiRes", "音轨名称")
        edit.setText(self.controls._names.get(path, ""))
        edit.textChanged.connect(lambda text: self._rename(path, text))
        source = ElidedLabel(path.name, self)
        source.setTextFormat(Qt.TextFormat.PlainText)
        source.setToolTip(str(path))
        buttons = []
        for icon, text, delta in ((FIF.UP, "上移", -1), (FIF.DOWN, "下移", 1)):
            button = TransparentToolButton(icon, self)
            bind_text(button.setToolTip, "HiRes", text)
            bind_text(button.setAccessibleName, "HiRes", text)
            button.clicked.connect(lambda _checked=False, step=delta: self._move(path, step))
            buttons.append(button)
        return _TrackRow(radio, edit, source, *buttons)

    def _rename(self, path: Path, text: str) -> None:
        self.controls._names[path] = text.strip()
        self.controls._refresh_choices()

    def _move(self, path: Path, step: int) -> None:
        order = self.controls._order
        position = order.index(path)
        order.insert(position + step, order.pop(position))
        self.controls._refresh_choices()
        self.sync_rows()
        self.scroll.ensureWidgetVisible(self.rows[path].name)

    def select(self, path: Path) -> None:
        self.rows[path].radio.setChecked(True)

    def refresh_names(self) -> None:
        for path, row in self.rows.items():
            row.name.setPlaceholderText(self.controls._suggested[path])

    def sync_rows(self) -> None:
        order = self.controls._order
        for path in self.rows.keys() - set(order):
            for widget in self.rows.pop(path):
                self.grid.removeWidget(widget)
                widget.deleteLater()
        for index, path in enumerate(order, 1):
            if path not in self.rows:
                self.rows[path] = self._make_row(path)
            row = self.rows[path]
            row.radio.setText(str(index))
            row.up.setEnabled(index > 1)
            row.down.setEnabled(index < len(order))
            for column, widget in enumerate(row):
                self.grid.addWidget(widget, index, column)
        self.select(self.controls.default_path)
        self.refresh_names()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)
