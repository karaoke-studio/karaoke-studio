"""Live captions for render controls, kept separate from project values."""

from PyQt6.QtCore import QEvent

from krok_helper.localization import add_choice as add_workbench_choice
from krok_helper.localization import bind_text, bound_widget, refresh_bound_text, tr


def t(source: str, **fields) -> str:
    text = tr("RenderWorkflow", source)
    return text.format(**fields) if fields else text


def bind(setter, source: str, **fields) -> None:
    bind_text(setter, "RenderWorkflow", source, **fields)


def caption(widget):
    return bound_widget(widget, "RenderWorkflow")


def add_choice(combo, source: str, *, userData=None, **fields) -> None:
    """Bind just this application-owned choice, even in a list of user roles."""
    add_workbench_choice(combo, "RenderWorkflow", source, userData=userData, fields=fields)


class WorkflowLanguageMixin:
    """Dialogs are often parented to the host window, outside the render page."""

    def retranslate_ui(self) -> None:
        refresh_bound_text(self)

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
