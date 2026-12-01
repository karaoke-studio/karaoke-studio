"""UI-owned labels for subtitle editing, project management and preview."""

from PyQt6.QtCore import QEvent
from krok_helper.localization import add_choice, bind_text, bound_widget, refresh_bound_text, tr


def t(source: str, **fields) -> str:
    template = tr("RenderEditor", source)
    return template.format(**fields) if fields else template


def bind(setter, source: str, **fields) -> None:
    bind_text(setter, "RenderEditor", source, **fields)


def caption(widget):
    return bound_widget(widget, "RenderEditor")


def property_text(source: str) -> str:
    return tr("RenderProperties", source)


def choice(combo, source, *, userData, context="RenderEditor"):
    add_choice(combo, context, source, userData=userData)


class EditorDialogLanguage:
    def retranslate_ui(self):
        refresh_bound_text(self)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
