"""Audio separation's presentation strings, including its shared output card."""

from krok_helper.messages import SourceMessage, exception_message
from krok_helper.localization import LocalizedText, bind_text, bound_widget, tr


class Message:
    """A translated InfoGrid value. Paths and third-party diagnostics stay plain strings."""

    def __init__(self, source: str, **fields) -> None:
        self.source = source
        self.fields = fields


def t(source: str, **fields) -> str:
    text = tr("Separation", source)
    return text.format(**fields) if fields else text


def service_error(message: str | BaseException) -> LocalizedText:
    """Only translate diagnostics produced by the workbench's separation backend."""
    message = exception_message(message)
    if isinstance(message, SourceMessage):
        return message.format_with(lambda source, /, **fields: LocalizedText("SeparationError", source, **fields))
    return LocalizedText("SeparationError", message)


def bind(setter, source: str, **fields) -> None:
    bind_text(setter, "Separation", source, **fields)


def caption(widget):
    return bound_widget(widget, "Separation")
