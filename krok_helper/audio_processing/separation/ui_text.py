"""Audio separation's presentation strings, including its shared output card."""

from krok_helper.localization import LocalizedText, bind_text, bound_widget, tr


class Message:
    """A translated InfoGrid value. Paths and third-party diagnostics stay plain strings."""

    def __init__(self, source: str, **fields) -> None:
        self.source = source
        self.fields = fields


def t(source: str, **fields) -> str:
    text = tr("Separation", source)
    return text.format(**fields) if fields else text


def service_error(message: str) -> LocalizedText:
    """Only translate diagnostics produced by the workbench's separation backend."""
    return LocalizedText("SeparationError", message)


def bind(setter, source: str, **fields) -> None:
    bind_text(setter, "Separation", source, **fields)


def caption(widget):
    return bound_widget(widget, "Separation")
