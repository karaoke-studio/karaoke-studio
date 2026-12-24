"""Workbench catalogs have their own lookup scope within the shared Qt application."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from PyQt6.QtCore import QCoreApplication, QLibraryInfo, QObject, QSignalBlocker, Qt, QTranslator
from PyQt6.QtWidgets import QComboBox
from krok_helper.config import DEFAULT_UI_LANGUAGE, WORKBENCH_LANGUAGE_CODES, normalize_language
from krok_helper.messages import SourceMessage, exception_message
from strange_uta_game.frontend.localization import (
    AVAILABLE_LANGUAGES,
    localization as sug_languages,
    resolve_auto_language,
)


_CATALOG_DIR = Path(__file__).parent / "assets" / "i18n"
# Order of the translations in each JSON entry.
_TRANSLATED_LANGUAGES = ("en_US", "ja_JP")
_catalog: dict[str, dict[str, str]] | None = None
_supplement: QTranslator | None = None
_choice: str | None = None
_effective = DEFAULT_UI_LANGUAGE
_TEXT_BINDINGS = "_workbenchUiText"
_CHOICE_ROLE = Qt.ItemDataRole.UserRole + 75
_BOUND_CHOICES = "_workbenchUiChoices"
_Widget = TypeVar("_Widget", bound=QObject)


def language_options() -> tuple[tuple[str, str], ...]:
    return tuple(
        (language.code, language.native_name)
        for language in AVAILABLE_LANGUAGES
        if language.code in WORKBENCH_LANGUAGE_CODES
    )


def load_catalog(language: str) -> dict[str, dict[str, str]]:
    """Read one language from the JSON catalogs as ``{context: {source: translation}}``."""
    index = _TRANSLATED_LANGUAGES.index(language)
    paths = sorted(_CATALOG_DIR.glob("*.json"))
    if not paths:
        raise FileNotFoundError(_CATALOG_DIR)
    catalog = {}
    for path in paths:
        for context, entries in json.loads(path.read_text(encoding="utf-8")).items():
            catalog[context] = {source: targets[index] for source, targets in entries.items()}
    return catalog


def tr(context: str, source: str) -> str:
    """Only a translation from the workbench's own context can replace its source."""
    catalog = _catalog
    if catalog is None:
        return source
    return catalog.get(context, {}).get(source) or source


class LocalizedText(str):
    """A string usable by Qt that also retains the template for an open dialog."""

    def __new__(cls, context: str, source: str, /, **fields):
        fields = {key: localized_processing_message(value) if isinstance(value, BaseException) else value
                  for key, value in fields.items()}
        result = super().__new__(cls, cls._format(context, source, fields))
        result.context = context
        result.source = source
        result.fields = fields
        return result

    @staticmethod
    def _format(context: str, source: str, fields: dict) -> str:
        template = tr(context, source)
        if not fields:
            return template
        return template.format(**{
            key: value.render() if isinstance(value, LocalizedText) else value
            for key, value in fields.items()
        })

    def render(self) -> str:
        return self._format(self.context, self.source, self.fields)

    def __getnewargs_ex__(self):
        return (self.context, self.source), self.fields


@dataclass(frozen=True)
class _Caption:
    # A QVariant converts str subclasses to plain QStrings. Keep the original
    # message, including any nested translated fields, in a Python object.
    message: LocalizedText


def localized_processing_message(message: BaseException | str) -> str:
    if isinstance(message, BaseException):
        if len(message.args) == 1 and isinstance(message.args[0], LocalizedText):
            return message.args[0]
        message = exception_message(message)
    if isinstance(message, SourceMessage):
        return message.format_with(lambda source, /, **fields: LocalizedText("MediaProcessing", source, **fields))
    return message


def bind_text(setter: Callable[[str], None], context: str, source: str, **fields) -> None:
    """Bind a UI-owned string to a widget setter. User fields remain verbatim."""
    widget = setter.__self__
    bindings = widget.property(_TEXT_BINDINGS) or {}
    message = source if isinstance(source, LocalizedText) else LocalizedText(context, source, **fields)
    bindings[setter.__name__] = _Caption(message)
    widget.setProperty(_TEXT_BINDINGS, bindings)
    setter(message.render())


def bound_widget(widget: _Widget, context: str) -> _Widget:
    """Register the static caption of a newly constructed text widget."""
    bind_text(widget.setText, context, widget.text())
    return widget


def add_choice(combo, context: str, source: str, *args, fields=None, **kwargs) -> None:
    """Bind a display caption to this item, independently of its application data."""
    fields = fields or {}
    message = source if isinstance(source, LocalizedText) else LocalizedText(context, source, **fields)
    combo.addItem(message.render(), *args, **kwargs)
    index = combo.count() - 1
    entry = _Caption(message)
    if isinstance(combo, QComboBox):
        combo.setItemData(index, entry, _CHOICE_ROLE)
    else:  # Fluent ComboBox stores its items outside Qt's item model.
        combo.items[index]._workbench_caption = entry
    combo.setProperty(_BOUND_CHOICES, True)


def _refresh_choices(combo) -> None:
    native = isinstance(combo, QComboBox)
    with QSignalBlocker(combo):
        for index in range(combo.count()):
            entry = (combo.itemData(index, _CHOICE_ROLE) if native
                     else getattr(combo.items[index], "_workbench_caption", None))
            if entry:
                label = entry.message.render()
                if label != combo.itemText(index):
                    combo.setItemText(index, label)


def refresh_bound_text(root: QObject) -> None:
    """Refresh only explicitly registered UI text, including lazily built children."""
    for widget in (root, *root.findChildren(QObject)):
        if widget.property(_BOUND_CHOICES):
            _refresh_choices(widget)
        for name, caption in (widget.property(_TEXT_BINDINGS) or {}).items():
            getattr(widget, name)(caption.message.render())


def apply_language(choice: str) -> str:
    """Prepare the host catalog before SUG dispatches Qt's LanguageChange events."""
    global _catalog, _choice, _effective, _supplement
    app = QCoreApplication.instance()
    if app is None:
        raise RuntimeError("A Qt application is required to apply the interface language")
    choice = normalize_language(choice)
    effective = resolve_auto_language() if choice == "auto" else choice
    if (_choice, _effective) == (choice, effective) and sug_languages.current_code == choice:
        return choice
    catalog = None
    if effective != DEFAULT_UI_LANGUAGE:
        try:
            catalog = load_catalog(effective)
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).error("无法加载语言包 %s，使用简体中文：%s", effective, error)
            return apply_language(DEFAULT_UI_LANGUAGE)

    _catalog = catalog
    if _supplement is not None:
        app.removeTranslator(_supplement)
        _supplement = None
    sug_languages.apply_language(choice)
    from krok_helper.ui_kit import workbench_ui_fonts
    workbench_ui_fonts().refresh()
    supplement_path = None
    if effective == "zh_CN":
        qt_dir = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
        supplement_path = qt_dir / "qtbase_zh_CN.qm"
    elif effective == "en_US":
        # SUG's last-resort translator returns the Chinese source for a miss.
        # Install exact-context additions above it, after SUG updates its stack.
        supplement_path = _CATALOG_DIR / "embedded_sug.en_US.qm"
    if supplement_path is not None:
        extra = QTranslator()
        if extra.load(str(supplement_path)):
            app.installTranslator(extra)
            _supplement = extra
    _choice, _effective = choice, effective
    return choice
