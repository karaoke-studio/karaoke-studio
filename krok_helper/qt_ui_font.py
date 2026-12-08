"""Qt widget font rendering shared by the workbench and standalone updater."""

from functools import lru_cache
import struct
import sys

from PyQt6.QtCore import QEvent, QObject, Qt, qFuzzyCompare
from PyQt6.QtGui import QFont, QGuiApplication, QPaintDevice, QRawFont
from PyQt6.QtWidgets import QApplication, QWidget


_TEXT_CONTROLS = (
    "QLabel", "QAbstractButton", "QLineEdit", "QTextEdit", "QPlainTextEdit",
    "QComboBox", "QAbstractSpinBox", "QAbstractItemView", "QGroupBox",
    "QProgressBar", "QTabBar", "QMenu", "QMenuBar", "QTipLabel", "QStatusBar",
    "QDockWidgetTitle", "QMdiSubWindowTitleBar",
)


_FONT_EVENTS = frozenset((QEvent.Type.FontChange, QEvent.Type.Show, QEvent.Type.DevicePixelRatioChange))


@lru_cache(maxsize=128)
def _gasp_ranges(font: QFont) -> tuple[tuple[int, int], ...]:
    """Read the matched face's OpenType ClearType preferences once per font."""
    raw = QRawFont.fromFont(font)
    if not raw.isValid():
        return ()
    table = bytes(raw.fontTable("gasp"))
    if len(table) < 4:
        return ()
    version, count = struct.unpack_from(">HH", table)
    if version != 1 or len(table) < 4 + count * 4:
        return ()
    return tuple(struct.iter_unpack(">HH", table[4:4 + count * 4]))


def _hinting(font: QFont, device: QPaintDevice | None = None) -> QFont.HintingPreference:
    if font.weight() >= QFont.Weight.DemiBold:
        return QFont.HintingPreference.PreferNoHinting
    app = QGuiApplication.instance()
    if device is not None:
        ratio = device.devicePixelRatioF()
        dpi = device.logicalDpiY()
    else:
        screen = app.primaryScreen() if isinstance(app, QGuiApplication) else None
        ratio = screen.devicePixelRatio() if screen else 1.0
        dpi = int(screen.logicalDotsPerInchY() + 0.5) if screen else 96

    size = font.pixelSize()
    if size < 0:
        # Match QFontDatabasePrivate::load: round point-sized requests to two
        # decimal places first, then to the integer logical pixel size.
        hundredths = int(font.pointSizeF() * dpi / 72 * 100 + 0.5)
        size = (hundredths + 50) // 100

    if size > 0 and isinstance(app, QGuiApplication):
        ppem = int(size * ratio + 0.5)
        # Pass a value copy: callers may change their QFont after this lookup.
        for upper, flags in _gasp_ranges(QFont(font)):
            if ppem <= upper:
                if not flags & 0x0008:  # GASP_SYMMETRIC_SMOOTHING
                    return QFont.HintingPreference.PreferVerticalHinting
                if flags & 0x0004:  # GASP_SYMMETRIC_GRIDFIT
                    # Below Qt's symmetric-mode cutoff, NoHinting would also
                    # disable the grid fitting that keeps small strokes distinct.
                    if size <= 16:
                        return QFont.HintingPreference.PreferVerticalHinting
                    # Qt's default keeps symmetric smoothing and grid fitting
                    # here. Qt tests the highest screen DPR for this choice.
                    if not qFuzzyCompare(app.devicePixelRatio(), 1.0):
                        return QFont.HintingPreference.PreferDefaultHinting
                return QFont.HintingPreference.PreferNoHinting

    # Fonts without version-1 guidance use Qt DirectWrite's size heuristic.
    if size > 16:
        return QFont.HintingPreference.PreferNoHinting
    return QFont.HintingPreference.PreferVerticalHinting


def windows_ui_font(font: QFont, *, device: QPaintDevice | None = None) -> QFont:
    """Make a paintable UI font after its family, size and weight have been set."""
    font = QFont(font)
    if sys.platform == "win32":
        font.setHintingPreference(_hinting(font, device))
    return font


class _WidgetFontPolicy(QObject):
    """Update text controls for their polished font and current screen."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self.controls = set(_TEXT_CONTROLS)
        self._updating: set[int] = set()
        # C++ class name -> whether it is (derived from) a text control.
        self._applies_cache: dict[str, bool] = {}

    def add_controls(self, names) -> None:
        self.controls.update(names)
        self._applies_cache.clear()

    def eventFilter(self, widget: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() in _FONT_EVENTS:
            self.handle(widget, event)
        return False

    def handle(self, widget: QObject, event: QEvent) -> None:
        """React to one of ``_FONT_EVENTS`` (delivered by the app event hub)."""
        # QWidgetWindow dispatches DevicePixelRatioChange to every descendant.
        if not isinstance(widget, QWidget):
            return
        key = id(widget)
        if key in self._updating or not self._applies_to(widget):
            return
        font = widget.font()
        hint = _hinting(font, widget)
        if font.hintingPreference() == hint:
            return

        # QStyleSheetStyle in Qt 6.11 saves the widget's own font here.
        # Writing back the polished font would pin the stylesheet's family,
        # size and weight even after the stylesheet is removed.
        base = widget.property("_q_styleSheetWidgetFont")
        if not isinstance(base, QFont):
            base = font if widget.testAttribute(Qt.WidgetAttribute.WA_SetFont) else QFont()
        base.setHintingPreference(hint)
        # setFont dispatches FontChange synchronously, including to children.
        self._updating.add(key)
        try:
            QWidget.setFont(widget, base)
        finally:
            self._updating.remove(key)

    def _applies_to(self, widget: QWidget) -> bool:
        meta = widget.metaObject()
        name = meta.className()
        applies = self._applies_cache.get(name)
        if applies is None:
            applies = False
            while meta is not None:
                if meta.className() in self.controls:
                    applies = True
                    break
                meta = meta.superClass()
            self._applies_cache[name] = applies
        return applies


def apply_windows_ui_font_hinting(
    app: QGuiApplication | None, *, painted_controls: tuple[str, ...] = (),
) -> None:
    """Smooth widget text without changing the default QFont used by renderers."""
    if sys.platform != "win32" or not isinstance(app, QApplication):
        return
    policy = getattr(app, "_workbench_widget_font_policy", None)
    if policy is None:
        from krok_helper.app_event_hub import app_event_hub

        policy = _WidgetFontPolicy(app)
        app._workbench_widget_font_policy = policy
        app_event_hub(app).subscribe(_FONT_EVENTS, policy.handle)
        app.fontDatabaseChanged.connect(_gasp_ranges.cache_clear)
    policy.add_controls(painted_controls)

    # Target text controls. A QPainter on a plain QWidget or QGraphicsView
    # viewport can render project lyrics and resolves its fonts against that
    # widget; giving QWidget itself this preference would change the output.
    for name in (*_TEXT_CONTROLS, *painted_controls):
        font = app.font(name)
        if font.hintingPreference() != _hinting(font):
            app.setFont(windows_ui_font(font), name)
