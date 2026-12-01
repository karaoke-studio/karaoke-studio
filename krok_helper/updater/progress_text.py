"""Structured progress messages also usable by non-Qt installer callbacks."""

from krok_helper.messages import SourceMessage


class UpdateStatus(SourceMessage):
    """Status or error message owned by the updater catalog."""


def error_detail(error: Exception) -> str:
    if len(error.args) == 1 and isinstance(error.args[0], UpdateStatus):
        return error.args[0]
    return str(error)


def localized_update_text(value: str) -> str:
    if not isinstance(value, UpdateStatus):
        return value
    # The download subprocess only transports messages and never imports Qt.
    from krok_helper.localization import tr

    def format_message(source, /, **fields):
        template = tr("Updater", source)
        return template.format(**fields) if fields else template

    return value.format_with(format_message)
