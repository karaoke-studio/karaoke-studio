from __future__ import annotations

from collections.abc import Callable
from functools import cache
from pathlib import Path

from PyQt6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer
from PyQt6.QtWidgets import QBoxLayout, QHBoxLayout, QLabel, QLayout, QSizePolicy

from krok_helper import ensure_sug_src_path
from krok_helper.localization import LocalizedText


_ORIGINAL_UTATEN_SPLIT = "_krok_helper_original_legacy_utaten_split"
_ORIGINAL_REFERENCE_SPLIT = "_krok_helper_original_split_reading_by_reference"


class _TransportLanguageFilter(QObject):
    """Keep the pinned embedded SUG's live playback controls during retranslation."""

    def __init__(self, transport, labels):
        super().__init__(transport)
        self.labels = labels

    def eventFilter(self, transport, event) -> bool:
        if event.type() != QEvent.Type.LanguageChange:
            return False
        for label, source in self.labels:
            label.setText(transport.tr(source))
        # Its normal handler rebuilds both sliders and loses their current
        # values, custom ranges and double-click defaults. Only these two
        # captions in this version of the bar need static retranslation.
        return True


def preserve_transport_on_language_change(transport) -> None:
    layout = transport.layout()
    labels = []
    for slider, source in ((transport.slider_speed, "速度"), (transport.slider_volume, "音量")):
        index = layout.indexOf(slider)
        if index <= 0:
            return
        label = layout.itemAt(index - 1).widget()
        if not isinstance(label, QLabel) or label.text() != transport.tr(source):
            return
        labels.append((label, source))
    transport.installEventFilter(_TransportLanguageFilter(transport, labels))


class _EmbeddedEditorToolbar(QObject):
    """Wrap SUG's existing controls onto two rows when their preferred widths do not fit."""

    def __init__(self, toolbar):
        super().__init__(toolbar)
        self.toolbar = toolbar
        self.layout = None
        self.rows = ()
        self.refresh = QTimer(self)
        self.refresh.setSingleShot(True)
        self.refresh.timeout.connect(self.update_rows)
        toolbar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        toolbar.installEventFilter(self)
        self.update_rows()

    def eventFilter(self, toolbar, event) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.LanguageChange, QEvent.Type.FontChange, QEvent.Type.LayoutRequest,
                    QEvent.Type.Resize, QEvent.Type.Show):
            self.refresh.start(0)
        return False

    def update_rows(self) -> None:
        toolbar = self.toolbar
        layout = toolbar.layout()
        if not isinstance(layout, QHBoxLayout):
            return
        if layout is not self.layout:
            # Keep each original widget, menu, signal connection and tab order.
            rows = (QHBoxLayout(), QHBoxLayout())
            for row in rows:
                row.setSpacing(layout.spacing())
            row = rows[0]
            while layout.count():
                item = layout.takeAt(0)
                if item.widget() is toolbar.btn_fulltext:
                    row = rows[1]
                row.addItem(item)
            layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
            layout.addLayout(rows[0])
            layout.addLayout(rows[1], 1)
            rows[0].setAlignment(Qt.AlignmentFlag.AlignLeft)
            self.rows = rows
            self.layout = layout
        first, last = self.rows
        margins = layout.contentsMargins()
        available = toolbar.width() - margins.left() - margins.right()
        width = first.sizeHint().width() + layout.spacing() + last.sizeHint().width()
        wrap = width > available
        direction = QBoxLayout.Direction.TopToBottom if wrap else QBoxLayout.Direction.LeftToRight
        if layout.direction() != direction:
            layout.setDirection(direction)
        row_height = first.sizeHint().height()
        height = margins.top() + margins.bottom() + row_height
        if wrap:
            height += layout.spacing() + last.sizeHint().height()
        if toolbar.minimumHeight() != height:
            toolbar.setFixedHeight(height)


def fit_embedded_editor_toolbar(toolbar) -> None:
    _EmbeddedEditorToolbar(toolbar)


def fit_inline_values(speed, zoom) -> None:
    """Leave room for the percentage suffix and a four-digit zoom multiplier."""
    for label, sample in ((speed, "100%"), (zoom, "1000.0")):
        label.editor.ensurePolished()
        width = label.editor.fontMetrics().horizontalAdvance(sample) + 12
        label.setMinimumWidth(max(label.minimumWidth(), width))


def _kata_to_hira(text: str) -> str:
    chars: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:
            chars.append(chr(code - 0x60))
        else:
            chars.append(ch)
    return "".join(chars)


def _restore_source_kana_script(source_reading: str, split_parts: list[str]) -> list[str]:
    if not source_reading or not split_parts:
        return split_parts

    normalized_source = _kata_to_hira(source_reading)
    normalized_parts = [_kata_to_hira(part) for part in split_parts]
    if "".join(normalized_parts) != normalized_source:
        return split_parts

    restored: list[str] = []
    offset = 0
    for normalized_part, fallback_part in zip(normalized_parts, split_parts):
        next_offset = offset + len(normalized_part)
        source_part = source_reading[offset:next_offset]
        if _kata_to_hira(source_part) == normalized_part:
            restored.append(source_part)
        else:
            restored.append(fallback_part)
        offset = next_offset

    if offset != len(source_reading):
        return split_parts
    return restored


def may_have_timing_recovery(settings: dict) -> bool:
    """Cheap preflight for the pinned SUG ProjectStore._crash_recovery_dirs.

    Importing ProjectStore starts the audio stack. Only the actual editor
    decides whether to prompt, including when this preflight fails.
    """
    from strange_uta_game import app_dirs

    auto_save = settings.get("auto_save") or {}
    dirs = {
        app_dirs.backup_dir(auto_save.get("backup_dir") or "") / ".temp",
        app_dirs.default_backup_dir() / ".temp",
        app_dirs.cache_dir(),
    }
    legacy = auto_save.get("legacy_temp_dirs")
    if isinstance(legacy, list):
        dirs.update(Path(str(item)) for item in legacy)
    return any(any(directory.glob(".*.sug.temp")) for directory in dirs)


class _EmbeddedCaption(LocalizedText):
    """Resolve SUG-owned prompts through its installed Qt catalogs on LanguageChange."""

    @staticmethod
    def _format(context, source, fields):
        return QCoreApplication.translate(context, source).format(**fields)


class _SingerColorDialog:
    @staticmethod
    def getColor(current, parent, title):
        from krok_helper.ui_kit import select_color

        # SUG stores opaque hex colours. A modeless picker can outlive the
        # split slot being edited, e.g. when another singer is loaded.
        if title == parent.tr("选择演唱者颜色"):
            title = _EmbeddedCaption("SingerEditDialog", "选择演唱者颜色")
        else:
            title = _EmbeddedCaption("SingerEditDialog", "选择颜色 {n}", n=parent._active_split_idx + 1)
        original = parent._all_split_colors()
        selected = select_color(current, parent, title, rgb_only=True)
        if selected.isValid() and parent._all_split_colors() != original:
            from PyQt6.QtGui import QColor

            return QColor()
        return selected


class _DictionaryInputDialog:
    @staticmethod
    def getText(parent, title, label):
        from PyQt6 import sip
        from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import FluentTextInputDialog

        context = "NetworkDictionaryDialog"
        source = "源名称：" if label == parent.tr("源名称：") else "源 URL（RL kakuteiyominet.php 兼容）："
        dialog = FluentTextInputDialog(
            _EmbeddedCaption(context, "添加源"), _EmbeddedCaption(context, source), parent=parent,
        )
        parent.finished.connect(dialog.reject)
        accepted = dialog.exec() == dialog.DialogCode.Accepted
        if sip.isdeleted(dialog):
            return "", False
        value = dialog.value()
        dialog.deleteLater()
        return value, accepted


def _show_singer_color_menu(dialog) -> None:
    from PyQt6.QtGui import QIcon
    from qfluentwidgets import Action, RoundMenu
    from strange_uta_game.frontend.singer.singer_interface import _make_singer_icon

    def load(source):
        # Use the stored colours even for older projects with stale color_mode.
        dialog._color = source.color
        dialog._split_colors = list(source.split_colors or ())
        dialog._active_split_idx = 0
        dialog._color_mode = "split" if dialog._split_colors else "solid"
        (dialog._rb_split if dialog._split_colors else dialog._rb_solid).setChecked(True)
        dialog._refresh_solid_swatch()
        dialog._rebuild_split_rows()
        dialog._update_panel_visibility()

    button = dialog._btn_load_color
    menu = RoundMenu(parent=button)
    menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    for singer in dialog._existing_singers:
        label = singer.name + (f"  [{singer.group}]" if singer.group else "")
        icon = QIcon(_make_singer_icon(singer.get_all_colors(), 32, 18))
        action = Action(icon, label, menu)
        action.triggered.connect(lambda _checked=False, source=singer: load(source))
        menu.addAction(action)
    menu.exec(button.mapToGlobal(button.rect().bottomLeft()))


@cache
def _patch_embedded_controls() -> None:
    """Adapt only the pinned SUG modules' local imports, never PyQt classes."""
    from qfluentwidgets import LineEdit, ListWidget, TableWidget, TransparentPushButton, setCustomStyleSheet
    from strange_uta_game.frontend.editor import line_detail_dialog
    from strange_uta_game.frontend.editor.timing import (
        auto_guide_dialog, dialogs, dict_candidate_dialog, inline_edit_label,
    )
    from strange_uta_game.frontend.fluent_widgets import ThemedMenuLineEdit
    from strange_uta_game.frontend.settings import dictionary_dialog, network_dictionary_dialog
    from strange_uta_game.frontend.settings.sub_interfaces import dictionary
    from strange_uta_game.frontend.singer import singer_interface

    def song_part(text, parent):
        edit = LineEdit(parent)
        edit.setText(text)
        return edit

    def inline_value(parent):
        # The timeline gives the editor exactly the label's rectangle. The
        # shell's form padding would leave only 8 px for the zoom value.
        edit = ThemedMenuLineEdit(parent)
        edit.setStyleSheet("QLineEdit { padding: 0; border-radius: 4px; font-size: 12px; }")
        return edit

    def detail_button(text):
        button = TransparentPushButton(text)
        compact = "TransparentPushButton { padding: 0; font-size: 12px; }"
        setCustomStyleSheet(button, compact, compact)
        return button

    class EmbeddedTable(TableWidget):
        def __init__(self, rows, columns, parent):
            super().__init__(parent)
            self.setColumnCount(columns)
            self.setRowCount(rows)
            self.setSelectionBehavior(self.SelectionBehavior.SelectItems)

    singer_interface.QColorDialog = _SingerColorDialog
    singer_interface.SingerEditDialog._on_load_from_singer = _show_singer_color_menu
    network_dictionary_dialog.QInputDialog = _DictionaryInputDialog
    line_detail_dialog.QLineEdit = song_part
    inline_edit_label.QLineEdit = inline_value
    dialogs.QPushButton = detail_button
    for module in (dialogs, auto_guide_dialog, dictionary):
        module.QListWidget = ListWidget
    for module in (dialogs, dict_candidate_dialog, dictionary_dialog, network_dictionary_dialog):
        module.QTableWidget = EmbeddedTable


def apply_sug_compat_patches() -> None:
    """Apply host-side compatibility patches for the embedded SUG runtime."""

    ensure_sug_src_path()
    _patch_preview_font_families()
    _patch_embedded_controls()
    from strange_uta_game.frontend.editor.timing import lyric_loader

    original_utaten_split: Callable[[str, str], tuple[list[str], bool]] | None = getattr(
        lyric_loader,
        _ORIGINAL_UTATEN_SPLIT,
        None,
    )
    if original_utaten_split is None:
        original_utaten_split = lyric_loader._legacy_utaten_split
        setattr(lyric_loader, _ORIGINAL_UTATEN_SPLIT, original_utaten_split)

    def _legacy_utaten_split_preserving_source_kana(
        word: str,
        reading: str,
    ) -> tuple[list[str], bool]:
        parts, is_ateji = original_utaten_split(word, reading)
        return _restore_source_kana_script(reading, parts), is_ateji

    lyric_loader._legacy_utaten_split = _legacy_utaten_split_preserving_source_kana

    original_reference_split: Callable[[str, list[str]], list[str] | None] | None = getattr(
        lyric_loader,
        _ORIGINAL_REFERENCE_SPLIT,
        None,
    )
    if original_reference_split is None:
        original_reference_split = lyric_loader._split_reading_by_reference
        setattr(lyric_loader, _ORIGINAL_REFERENCE_SPLIT, original_reference_split)

    def _split_reading_by_reference_preserving_source_kana(
        reading: str,
        tokens: list[str],
    ) -> list[str] | None:
        split = original_reference_split(reading, tokens)
        if split is not None:
            return split
        if not tokens:
            return None
        normalized_tokens = [_kata_to_hira(token) for token in tokens]
        if "".join(normalized_tokens) != _kata_to_hira(reading):
            return None
        return _restore_source_kana_script(reading, normalized_tokens)

    lyric_loader._split_reading_by_reference = _split_reading_by_reference_preserving_source_kana


def _patch_preview_font_families() -> None:
    """Supply the lyric fallback chain to SUG versions predating lyrics_font."""
    from functools import wraps
    from PyQt6.QtGui import QFontMetrics
    from strange_uta_game.frontend import font_utils
    from strange_uta_game.frontend.editor.timing.karaoke_preview import KaraokePreview

    from krok_helper.ui_kit import pin_lyric_font_style

    if hasattr(font_utils, "pin_lyric_font_style"):
        return
    if hasattr(font_utils, "lyrics_font"):
        original_font = font_utils.lyrics_font
        if not getattr(original_font, "_krok_pinned_style", False):
            @wraps(original_font)
            def lyrics_font(*args, **kwargs):
                return pin_lyric_font_style(original_font(*args, **kwargs))

            lyrics_font._krok_pinned_style = True
            font_utils.lyrics_font = lyrics_font
        return
    original = KaraokePreview.set_font_sizes
    if getattr(original, "_krok_font_fallback", False):
        return

    @wraps(original)
    def set_font_sizes(self, *args, **kwargs):
        original(self, *args, **kwargs)
        changed = False
        for name in ("current", "context", "ruby"):
            font = getattr(self, "_font_" + name)
            old_style = font.styleName()
            pin_lyric_font_style(font)
            if font.styleName() != old_style:
                setattr(self, "_fm_" + name, QFontMetrics(font))
                changed = True
            families = font.families()
            default = font_utils.DEFAULT_FONT_FAMILY
            if not any(family.casefold() == default.casefold() for family in families):
                font.setFamilies(families + [default])
                setattr(self, "_fm_" + name, QFontMetrics(font))
                changed = True
        if changed:
            # Font metrics and layout caches must use the same request as painting.
            self._sentence_cache.clear()
            self._line_versions.clear()
            self._global_version += 1
            self._recompute_visible_lines()
            self._recompute_marker_glyph_top()
            self.update()

    set_font_sizes._krok_font_fallback = True
    KaraokePreview.set_font_sizes = set_font_sizes
