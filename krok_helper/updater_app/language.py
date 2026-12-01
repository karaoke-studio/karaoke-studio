"""Translation scope for the updater process, including its temporary one-file copy."""

from copy import copy
from pathlib import Path

from krok_helper.messages import SourceMessage

from PyQt6.QtCore import QCoreApplication, QLibraryInfo, QLocale, QTranslator


class LocalizedLogArguments:
    """Render owned error details only on the GUI handler's copy of a log record."""

    def format(self, record):
        def render(source, /, **fields):
            template = QCoreApplication.translate("UpdaterLog", source)
            return template.format(**fields) if fields else template

        if isinstance(record.args, tuple) and any(isinstance(arg, SourceMessage) for arg in record.args):
            record = copy(record)
            record.args = tuple(arg.format_with(render) if isinstance(arg, SourceMessage) else arg
                                for arg in record.args)
        return super().format(record)


def ui_text(source: str, /, **fields) -> str:
    template = QCoreApplication.translate("UpdaterGUI", source)
    return template.format(**fields) if fields else template


def append_ui_log(window, source: str, /, **fields) -> None:
    window.append_log(ui_text(source, **fields), source.format(**fields))


def load_translator(app, app_dir: str, locale: str, internal_name: str = "_internal"):
    """Match SUG's loader signature and keep catalogs alive until its event loop ends."""
    if not locale or locale == "auto":
        language = QLocale.system().name().split("_", 1)[0]
        locale = {"zh": "zh_CN", "ja": "ja_JP"}.get(language, "en_US")
    translator = QTranslator(app)
    if locale in ("zh_CN", "ja_JP"):
        standard = QTranslator(translator)
        qt_language = "ja" if locale == "ja_JP" else "zh_CN"
        qt_dir = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        if standard.load(f"qtbase_{qt_language}", qt_dir):
            app.installTranslator(standard)
    if locale in ("en_US", "ja_JP"):
        path = Path(__file__).parent / "i18n" / f"updater.{locale}.qm"
        if translator.load(str(path)):
            app.installTranslator(translator)
    return translator
