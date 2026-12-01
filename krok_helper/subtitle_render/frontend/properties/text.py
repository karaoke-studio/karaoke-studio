"""Presentation strings in the subtitle property editor."""

from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QFrame, QWidget

from krok_helper.localization import add_choice as add_workbench_choice
from krok_helper.localization import LocalizedText, bind_text, bound_widget, refresh_bound_text
from krok_helper.qfluent_compat import ModelessDialog


def t(source: str, /, **fields) -> str:
    return LocalizedText("RenderProperties", source, **fields)


def bind(setter, source: str, **fields) -> None:
    bind_text(setter, "RenderProperties", source, **fields)


def icon_tip(widget, source: str) -> None:
    bind(widget.setToolTip, source)
    bind(widget.setAccessibleName, source)


def caption(widget):
    return bound_widget(widget, "RenderProperties")


def add_choice(combo, source: str, *args, **kwargs) -> None:
    add_workbench_choice(combo, "RenderProperties", source, *args, **kwargs)


class PropertyPopover(QFrame):
    """A detached property popover receives the application's language event."""

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)


class PropertyDialog(ModelessDialog):
    """Property dialogs can stay open while the workbench switches language."""

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            refresh_bound_text(self)


def retranslate_properties(panel: QWidget) -> None:
    """Update registered captions without calling any editor's style or model setters."""
    from .controls.page_navigation import PropertyPageNavigation
    from .controls.inputs import WheelFocusedFontComboBox

    refresh_bound_text(panel)
    # Summaries include the newly translated choices. Preserve open disclosures and style values.
    if getattr(panel, "_animation_card", None) is not None:
        panel._animation_card.refresh()
    for combo in panel.findChildren(WheelFocusedFontComboBox):
        combo.refresh_inheritance_caption()
    if hasattr(panel, "_singer_combo"):
        panel._sync_scheme_combo_width()
    for nav in panel.findChildren(PropertyPageNavigation):
        nav.refresh_caption_widths()
