"""Host-side compatibility fixes for PyQt6-Fluent-Widgets."""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Callable

from PyQt6 import sip
from PyQt6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QEventLoop, QPoint, Qt, QTimer
from PyQt6.QtWidgets import QApplication, QDialog, QFrame, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import Dialog, ScrollArea, SubtitleLabel, ToolTip

from krok_helper.ui_motion import can_animate


_PATCH_MARKER = "_krok_menu_lifetime_safe"
_POPUP_DWM_PATCH_MARKER = "_krok_popup_dwm_clean"
_TOOLTIP_PATCH_MARKER = "_krok_parentless_tooltip"
_TOOLTIP_SHADOW_PATCH_MARKER = "_krok_slim_tooltip_shadow"
_FLUENT_TOOLTIP_FILTER_ATTRIBUTE = "_strange_uta_game_fluent_tooltip_filter"
_manual_tooltips = {}
_modeless_dialogs: set[QDialog] = set()


def _prepare_modeless_dialog(dialog: QDialog) -> None:
    """Keep a dialog top-level and interactive without disabling the workbench."""

    dialog.setModal(False)
    dialog.setWindowModality(Qt.WindowModality.NonModal)
    dialog.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)


def show_modeless_dialog(dialog: QDialog) -> QDialog:
    """Show a dialog without a mask and retain it until the user closes it."""

    _prepare_modeless_dialog(dialog)
    _modeless_dialogs.add(dialog)

    def release(*_args) -> None:
        _modeless_dialogs.discard(dialog)

    def release_finished(*_args) -> None:
        release()
        dialog.deleteLater()

    dialog.finished.connect(release_finished)
    dialog.destroyed.connect(release)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog


def exec_modeless_dialog(dialog: QDialog) -> int:
    """Wait for a modeless dialog while keeping the whole workbench usable.

    This preserves the return-value contract of the old ``QDialog.exec()``
    call sites without enabling Qt modality or a Fluent mask.  The nested event
    loop only pauses the caller; other pages and the main window keep receiving
    input.
    """

    _prepare_modeless_dialog(dialog)
    loop = QEventLoop()
    result = int(QDialog.DialogCode.Rejected)
    finished = False

    def finish(code: int = int(QDialog.DialogCode.Rejected)) -> None:
        nonlocal result, finished
        result = int(code)
        finished = True
        if loop.isRunning():
            loop.quit()

    dialog.finished.connect(finish)
    dialog.destroyed.connect(loop.quit)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    if dialog.isVisible() and not finished:
        loop.exec()
    return result


def vertical_scroll_area(parent: QWidget | None = None) -> ScrollArea:
    area = ScrollArea(parent)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.enableTransparentBackground()
    return area


def dialog_layout(dialog: QDialog, *, heading: bool = False, spacing: int = 12) -> QVBoxLayout:
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 20, 24, 20)
    layout.setSpacing(spacing)
    if heading:
        title = SubtitleLabel(dialog.windowTitle(), dialog)
        dialog.windowTitleChanged.connect(title.setText)
        layout.addWidget(title)
    return layout


def dialog_actions(*buttons: QWidget, leading: QWidget | None = None) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)
    if leading is not None:
        row.addWidget(leading)
    row.addStretch(1)
    for button in buttons:
        button.setMinimumWidth(max(88, button.minimumWidth()))
        row.addWidget(button)
    return row


class ModelessDialog(QDialog):
    """QDialog whose synchronous API does not disable the workbench.

    On Windows it also wears the workbench title bar, so the caption follows the
    theme together with the content instead of the system colors.
    """

    _title_bar = None

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        _prepare_modeless_dialog(self)

    def setVisible(self, visible: bool) -> None:  # noqa: N802
        # Subclasses build their layout and set their size after this class is
        # constructed, so the first show is the earliest moment both are known.
        if visible and self._title_bar is None and QApplication.platformName() == "windows":
            from krok_helper.workbench_titlebar import install_dialog_titlebar

            self._title_bar = install_dialog_titlebar(self)
            if self._title_bar is not None and self.testAttribute(Qt.WidgetAttribute.WA_Resized):
                # Qt creates the window with room for a system caption, which the
                # title bar turns into client area. Take that height back unseen.
                size = self.size()
                self.winId()
                self.resize(size)
        super().setVisible(visible)

    def showEvent(self, event) -> None:  # noqa: N802
        if self._title_bar is not None and not event.spontaneous():
            self._title_bar.claim_caption()
            self._title_bar.sync_window()
        super().showEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self._title_bar is not None:
            self._title_bar.update_state()

    def nativeEvent(self, event_type, message):  # noqa: N802
        bar = self._title_bar
        return bar.native_event(message) if bar is not None else (False, 0)

    def exec(self) -> int:
        return exec_modeless_dialog(self)


class HostFluentMessageDialog(Dialog):
    """Modeless Fluent dialog for pages embedded in the workbench window.

    ``qfluentwidgets.MessageBox`` is itself a child-sized mask dialog.  In the
    workbench's stacked-page hierarchy that mask can remain above its content
    and consume mouse input.  A real top-level ``Dialog`` without Qt modality
    or a dim layer keeps both the dialog and the rest of the workbench usable.
    """

    def __init__(self, title: str, content: str, parent=None) -> None:
        from krok_helper.theme_workbench import style_message_dialog

        anchor = resolve_fluent_dialog_parent(parent)
        super().__init__(title, content, anchor)
        style_message_dialog(self)
        self._message_title = title
        self._message_body = content
        self.setTitleBarVisible(False)
        _prepare_modeless_dialog(self)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() != QEvent.Type.LanguageChange or not hasattr(self, "_message_body"):
            return
        from krok_helper.localization import LocalizedText, refresh_bound_text

        refresh_bound_text(self)
        if isinstance(self._message_title, LocalizedText):
            title = self._message_title.render()
            self.titleLabel.setText(title)
            self.windowTitleLabel.setText(title)
        if isinstance(self._message_body, LocalizedText):
            self.content = self._message_body.render()
            self._adjustText()
        self.setFixedSize(self.sizeHint())

    def _ensure_active(self) -> None:
        self.raise_()
        self.activateWindow()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._ensure_active()
        QTimer.singleShot(0, self._ensure_active)

    def exec(self) -> int:
        return exec_modeless_dialog(self)


def apply_qfluent_stylesheet_cache() -> None:
    """Reuse template substitutions without caching widgets or their styles."""
    from qfluentwidgets.common import style_sheet as sheets

    render = getattr(sheets, "renderQss", None)
    if not callable(render) or getattr(render, "_krok_cached", False):
        return
    config = sheets.qconfig

    @lru_cache(maxsize=128)
    def rendered(qss, dark, accent, families):
        return render(qss)

    def render_qss(qss):
        # Include the actual template, including any custom and per-widget
        # rules. Read live inputs so previews and switches need no invalidation.
        return rendered(
            qss, sheets.isDarkTheme(), config.get(config._cfg.themeColor).getHsvF(),
            tuple(config.get(config.fontFamilies)),
        )

    render_qss._krok_cached = True
    sheets.renderQss = render_qss


class _SharedStyleFactory:
    """``QStyleFactory`` whose styles are shared and live as long as the application."""

    def __init__(self, factory) -> None:
        self._factory = factory
        self._styles = {}

    def create(self, key: str):
        style = self._styles.get(key)
        if style is None or sip.isdeleted(style):
            style = self._factory.create(key)
            if style is not None:
                style.setParent(QApplication.instance())
                self._styles[key] = style
        return style


def apply_qfluent_dynamic_style_patch() -> None:
    """Keep the styles set by ``updateDynamicStyle`` alive longer than their widgets.

    On Windows with Qt 6.8+, qfluentwidgets gives every text editor, list, table and
    tree its own ``windowsvista`` style. ``QWidget.setStyle`` takes no ownership, so
    only the widget's Python wrapper keeps that style. After ``deleteLater`` a garbage
    collection could free the style while the widget still waited for its deferred
    delete, and polishing the widget then crashed the process.
    """
    from qfluentwidgets.common import style_sheet as sheets

    # Widgets import updateDynamicStyle by name. Replace what it looks up instead.
    factory = getattr(sheets, "QStyleFactory", None)
    if factory is not None and not isinstance(factory, _SharedStyleFactory):
        sheets.QStyleFactory = _SharedStyleFactory(factory)


# Memory safety must not depend on which page or test imports the shell first.
apply_qfluent_dynamic_style_patch()


ICON_CACHE_LIMIT = 512
# Sub-pixel placements are kept apart to 1/64 device pixel: a 1/16 px shift already
# changes a hard edge by ~16 levels. Real layouts use only a few placements.
_ICON_OFFSET_STEPS = 64


def apply_qfluent_icon_cache() -> None:
    """Paint Fluent SVG icons from cached pixmaps.

    qfluentwidgets builds a ``QSvgRenderer`` for every icon on every paint, and a
    coloured icon first re-parses its SVG file into a DOM (``writeSvg``). With a few
    dozen icons on a page this took several milliseconds of each scroll frame.

    Icons are keyed by their SVG content, so theme and colour changes need no
    invalidation. A pixmap is drawn 1:1 at the device pixel the icon started on, with
    the sub-pixel remainder baked into the pixmap; painters that rotate, shear or
    blend specially still render the SVG, with a cached renderer.
    """
    from collections import OrderedDict

    from PyQt6.QtCore import QByteArray, QPointF, QRectF
    from PyQt6.QtGui import QImage, QPainter, QPixmap, QTransform
    from PyQt6.QtSvg import QSvgRenderer
    from qfluentwidgets.common import icon as icons

    if getattr(icons.drawSvgIcon, "_krok_cached", False):
        return
    write = icons.writeSvg
    renderers: OrderedDict = OrderedDict()
    pixmaps: OrderedDict = OrderedDict()

    @lru_cache(maxsize=256)
    def written(path, indexes, attributes):
        return write(path, None if indexes is None else list(indexes), **dict(attributes))

    def write_svg(iconPath, indexes=None, **attributes):  # noqa: N803 - qfluentwidgets signature
        try:
            key = (iconPath, None if indexes is None else tuple(indexes), tuple(sorted(attributes.items())))
            hash(key)
        except TypeError:
            return write(iconPath, indexes, **attributes)
        return written(*key)

    def remember(cache: OrderedDict, key, make):
        value = cache.get(key)
        if value is None:
            value = cache[key] = make()
            if len(cache) > ICON_CACHE_LIMIT:
                cache.popitem(last=False)
        else:
            cache.move_to_end(key)
        return value

    def renderer(key) -> QSvgRenderer:
        return remember(renderers, key, lambda: QSvgRenderer(key))

    def rendered(key, width, height, dx, dy) -> QPixmap:
        def make() -> QPixmap:
            image = QImage(math.ceil(dx + width), math.ceil(dy + height), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(0)
            painter = QPainter(image)
            renderer(key).render(painter, QRectF(dx, dy, width, height))
            painter.end()
            return QPixmap.fromImage(image)

        return remember(pixmaps, (key, width, height, dx, dy), make)

    def snap(value: float) -> float:
        return round(value * _ICON_OFFSET_STEPS) / _ICON_OFFSET_STEPS

    def draw_svg_icon(icon, painter, rect):
        key = bytes(icon) if isinstance(icon, (QByteArray, bytearray)) else icon
        rect = QRectF(rect)
        device = painter.deviceTransform()
        scale = device.m11()
        if (
            rect.isEmpty()
            or device.type().value > QTransform.TransformationType.TxScale.value
            or scale <= 0
            or device.m22() != scale
            or painter.compositionMode() != QPainter.CompositionMode.CompositionMode_SourceOver
        ):
            renderer(key).render(painter, rect)
            return
        origin = device.map(rect.topLeft())
        left, top = math.floor(origin.x()), math.floor(origin.y())
        pixmap = rendered(
            key, snap(rect.width() * scale), snap(rect.height() * scale),
            snap(origin.x() - left), snap(origin.y() - top),
        )
        pixmap.setDevicePixelRatio(scale)
        # Logical point that lands exactly on device pixel (left, top).
        target = device.inverted()[0].map(QPointF(left, top))
        painter.drawPixmap(target, pixmap)

    draw_svg_icon._krok_cached = True
    write_svg._krok_cached = True
    icons.drawSvgIcon = draw_svg_icon
    icons.writeSvg = write_svg
    # Modules that imported the helpers by name keep their own references.
    from qfluentwidgets import common
    from qfluentwidgets.components.widgets import info_bar

    for module in (common, info_bar):
        if getattr(module, "drawSvgIcon", None) is not None:
            module.drawSvgIcon = draw_svg_icon
        if getattr(module, "writeSvg", None) is not None:
            module.writeSvg = write_svg


def apply_qfluent_menu_lifetime_patch() -> None:
    """Ignore animation frames delivered after a Fluent menu was destroyed.

    PyQt6-Fluent-Widgets 1.11.2 makes combo menus ``WA_DeleteOnClose`` while
    their popup ``QPropertyAnimation`` can still emit ``valueChanged``.  Fast
    clicks can therefore call ``_updateMenuViewport`` with an already deleted
    ``MenuActionListWidget`` and terminate the application from the Qt slot.
    """

    from PyQt6 import sip
    from qfluentwidgets.components.widgets.menu import MenuAnimationManager

    current: Callable = MenuAnimationManager._updateMenuViewport
    if getattr(current, _PATCH_MARKER, False):
        return

    original = current

    def _update_menu_viewport_if_alive(self) -> None:
        menu = getattr(self, "menu", None)
        if menu is None or sip.isdeleted(menu):
            return
        view = getattr(menu, "view", None)
        if view is None or sip.isdeleted(view):
            return
        try:
            original(self)
        except RuntimeError:
            # Qt can delete the viewport between the checks above and the
            # original method's two C++ calls.  Suppress only that race.
            if sip.isdeleted(menu) or sip.isdeleted(view):
                return
            viewport = getattr(view, "viewport", lambda: None)()
            if viewport is None or sip.isdeleted(viewport):
                return
            raise

    setattr(_update_menu_viewport_if_alive, _PATCH_MARKER, True)
    setattr(_update_menu_viewport_if_alive, "_krok_original", original)
    MenuAnimationManager._updateMenuViewport = _update_menu_viewport_if_alive


def _tune_menu_motion(menu) -> None:
    from qfluentwidgets.components.widgets.combo_box import ComboBoxBase, ComboBoxMenu
    from qfluentwidgets.components.widgets.menu import (
        DropDownMenuAnimationManager, FadeInDropDownMenuAnimationManager,
        FadeInPullUpMenuAnimationManager, PullUpMenuAnimationManager,
    )

    manager = getattr(menu, "aniManager", None)
    if not isinstance(manager, (DropDownMenuAnimationManager, PullUpMenuAnimationManager,
                                FadeInDropDownMenuAnimationManager, FadeInPullUpMenuAnimationManager)):
        return
    motion = getattr(manager, "aniGroup", manager.ani)
    if motion.state() != QAbstractAnimation.State.Running:
        return
    # The embedded theme turns even PULL_UP into a downward fade. Keep its
    # native window handling, but restore the anchor above a low combo box.
    owner = menu.parentWidget()
    if (isinstance(menu, ComboBoxMenu) and isinstance(owner, ComboBoxBase)
            and isinstance(manager, FadeInDropDownMenuAnimationManager)):
        top = owner.mapToGlobal(QPoint()).y()
        end = manager.ani.endValue()
        above = top - menu.height() + 2
        if end.y() < top + owner.height() // 2 and above >= owner.screen().availableGeometry().top():
            end.setY(above)
            manager.ani.setStartValue(end + QPoint(0, 8))
            manager.ani.setEndValue(end)

    if not can_animate(menu):
        motion.setCurrentTime(motion.duration())
        return
    for animation in (manager.ani, getattr(manager, "opacityAni", None)):
        if animation is not None:
            animation.setDuration(120)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)


def apply_qfluent_popup_dwm_patch() -> None:
    """Remove the Windows 11 DWM outer border drawn around translucent Fluent popups.

    ``CalendarView``, ``PickerPanel`` and ``RoundMenu`` use ``WA_TranslucentBackground``
    with outer margins reserved for their drop shadow.  On Windows 11, DWM rounds the
    outer top-level popup HWND and strokes a visible 1 px gray frame around that
    transparent margin unless ``DWMWCP_DONOTROUND`` / ``DWMWA_COLOR_NONE`` is set.
    """

    from PyQt6.QtWidgets import QStyleFactory
    from qfluentwidgets.components.date_time.calendar_view import CalendarView
    from qfluentwidgets.components.date_time.picker_base import PickerPanel
    from qfluentwidgets.components.widgets.menu import RoundMenu

    from krok_helper import ui_kit

    for cls, force_fusion in ((CalendarView, True), (PickerPanel, True), (RoundMenu, False)):
        current_show = cls.showEvent
        if getattr(current_show, _POPUP_DWM_PATCH_MARKER, False):
            continue

        def _make_show(original, use_fusion: bool):
            def _clean_popup_show(self, event) -> None:
                if use_fusion and not getattr(self, "_krok_fusion_applied", False):
                    fusion = QStyleFactory.create("fusion")
                    if fusion is not None:
                        self.setStyle(fusion)
                    self._krok_fusion_applied = True
                original(self, event)
                ui_kit.disable_dwm_popup_frame(self)
                if isinstance(self, RoundMenu):
                    _tune_menu_motion(self)

            setattr(_clean_popup_show, _POPUP_DWM_PATCH_MARKER, True)
            setattr(_clean_popup_show, "_krok_original", original)
            return _clean_popup_show

        cls.showEvent = _make_show(current_show, force_fusion)


class _WorkbenchToolTip(ToolTip):
    """Reverse Fluent's opacity animation on leave, including a second hover."""

    def __init__(self, text: str):
        from krok_helper.theme_workbench import style_workbench_tooltip

        super().__init__(text)
        style_workbench_tooltip(self)
        self.opacityAni.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.opacityAni.finished.connect(self._finish_fade)

    def showEvent(self, event) -> None:
        from krok_helper.ui_kit import disable_dwm_popup_frame

        self.opacityAni.setDirection(QAbstractAnimation.Direction.Forward)
        self.opacityAni.setDuration(100 if can_animate(self) else 0)
        super().showEvent(event)
        disable_dwm_popup_frame(self)

    def show(self) -> None:
        if not self.isVisible():
            super().show()
            return
        # Reusing a still-visible tooltip does not generate another showEvent.
        self.opacityAni.setDirection(QAbstractAnimation.Direction.Forward)
        self.timer.stop()
        if self.duration() > 0:
            self.timer.start(self.duration() + self.opacityAni.duration() - self.opacityAni.currentTime())

    def hide(self) -> None:
        self.timer.stop()
        if not self.opacityAni.currentTime() or not can_animate(self):
            super().hide()
            return
        self.opacityAni.setDirection(QAbstractAnimation.Direction.Backward)
        if self.opacityAni.state() != QAbstractAnimation.State.Running:
            self.opacityAni.start()

    def _finish_fade(self) -> None:
        if self.opacityAni.direction() == QAbstractAnimation.Direction.Backward:
            super().hide()

    def hideEvent(self, event) -> None:
        self.opacityAni.stop()
        super().hideEvent(event)


def apply_qfluent_tooltip_parent_patch() -> None:
    """Keep Fluent tooltips out of host-level ``QWidget`` stylesheet cascades.

    qfluentwidgets parents ``ToolTipFilter`` popups to ``parent().window()``.
    The workbench stylesheet intentionally lives on the main window, so broad
    host selectors can cascade into these transient popup widgets and paint an
    extra background around the Fluent tooltip card.  Parentless tooltips keep
    qfluentwidgets' own transparent top-level popup behavior intact.
    """

    from qfluentwidgets.components.widgets.tool_tip import ToolTipFilter
    from PyQt6.QtGui import QCursor
    from PyQt6.QtWidgets import QApplication

    current_init: Callable = ToolTip.__init__
    if not getattr(current_init, _TOOLTIP_SHADOW_PATCH_MARKER, False):
        original_init = current_init

        def _slim_tooltip_init(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            self.layout().setContentsMargins(1, 1, 1, 2)
            self.shadowEffect.setBlurRadius(2)
            self.shadowEffect.setOffset(0, 1)

        setattr(_slim_tooltip_init, _TOOLTIP_SHADOW_PATCH_MARKER, True)
        setattr(_slim_tooltip_init, "_krok_original", original_init)
        ToolTip.__init__ = _slim_tooltip_init

    current: Callable = ToolTipFilter._createToolTip
    if getattr(current, _TOOLTIP_PATCH_MARKER, False):
        return

    def _create_parentless_tooltip(self):
        tip = _WorkbenchToolTip(self.parent().toolTip())
        self.destroyed.connect(tip.deleteLater)
        return tip

    original_show = ToolTipFilter.showToolTip

    def _show_hovered_tooltip(self):
        # Enter can arrive while building a hidden dialog, or become stale during the delay.
        owner = self.parent()
        if not self.isEnter or not owner.isVisible() or not self._canShowToolTip():
            self.hideToolTip()
            return
        hovered = QApplication.widgetAt(QCursor.pos())
        if hovered is not owner and (hovered is None or not owner.isAncestorOf(hovered)):
            self.hideToolTip()
            return
        if self._tooltip.duration() <= 0:
            self._tooltip.setDuration(10_000)
        original_show(self)

    setattr(_create_parentless_tooltip, _TOOLTIP_PATCH_MARKER, True)
    setattr(_create_parentless_tooltip, "_krok_original", current)
    ToolTipFilter._createToolTip = _create_parentless_tooltip
    ToolTipFilter.showToolTip = _show_hovered_tooltip


def install_fluent_tooltip(widget, show_delay: int = 300, position=None):
    """Install one independently timed Fluent tooltip filter on ``widget``.

    The attribute name intentionally matches SUG's application-wide manager.
    Whichever side installs first therefore owns the sole filter, avoiding a
    second timer when the embedded editor initializes later.
    """

    from qfluentwidgets import ToolTipFilter, ToolTipPosition

    apply_qfluent_tooltip_parent_patch()
    if position is None:
        position = ToolTipPosition.TOP
    existing = getattr(widget, _FLUENT_TOOLTIP_FILTER_ATTRIBUTE, None)
    if existing is not None:
        existing.setToolTipDelay(show_delay)
        existing.position = position
        return existing
    tooltip_filter = ToolTipFilter(widget, show_delay, position)
    widget.installEventFilter(tooltip_filter)
    setattr(widget, _FLUENT_TOOLTIP_FILTER_ATTRIBUTE, tooltip_filter)
    return tooltip_filter


def show_fluent_tooltip(
    text: str,
    *,
    parent=None,
    global_pos=None,
    duration: int = 1600,
    position=None,
) -> None:
    """Show a short qfluentwidgets tooltip, replacing native ``QToolTip``."""

    if not text:
        hide_fluent_tooltip(parent=parent)
        return

    from qfluentwidgets import ToolTipPosition

    apply_qfluent_tooltip_parent_patch()
    key = id(parent) if parent is not None else 0
    tooltip = _manual_tooltips.get(key)
    if tooltip is None:
        tooltip = _WorkbenchToolTip(text)
        _manual_tooltips[key] = tooltip
        tooltip.destroyed.connect(
            lambda _obj=None, tooltip_key=key: _manual_tooltips.pop(tooltip_key, None)
        )
        if parent is not None:
            try:
                parent.destroyed.connect(
                    lambda _obj=None, tooltip_key=key: _manual_tooltips.pop(tooltip_key, None)
                )
            except RuntimeError:
                _manual_tooltips.pop(key, None)
                return
    else:
        tooltip.setText(text)
    tooltip.setDuration(duration)

    if global_pos is not None:
        tooltip.move(global_pos)
    elif parent is not None:
        tooltip.adjustPos(parent, position or ToolTipPosition.TOP)
    tooltip.show()


def hide_fluent_tooltip(*, parent=None) -> None:
    """Hide a tooltip shown by :func:`show_fluent_tooltip`."""

    key = id(parent) if parent is not None else 0
    tooltip = _manual_tooltips.get(key)
    if tooltip is not None:
        try:
            tooltip.hide()
        except RuntimeError:
            _manual_tooltips.pop(key, None)


def resolve_fluent_dialog_parent(parent):
    """把控件解析成它的顶层窗口，供遮罩式 Fluent 对话框使用。

    ``MessageBox`` / ``MessageBoxBase`` 都继承 ``MaskDialogBase``：遮罩只覆盖传入
    的 parent。直接传内层页面（比如 QStackedWidget 里的某一页）的话，遮罩盖不住
    导航栏，视觉上像是弹窗漏在半个界面上；而且 parent 为 ``None`` 时构造会直接崩
    （内部要访问 ``parent.width()``）。这里统一升到顶层窗口，并对 None 兜底。
    """

    from PyQt6.QtWidgets import QApplication

    if parent is not None:
        try:
            window = parent.window()
            if window is not None:
                return window
        except (AttributeError, RuntimeError):
            pass

    app = QApplication.instance()
    if app is None:
        return parent
    active = app.activeWindow()
    if active is not None:
        return active
    return next((widget for widget in app.topLevelWidgets() if widget.isVisible()), parent)


def show_fluent_info(parent, text: str, *, title: str = "", yes_text: str = "确定") -> None:
    """以 Fluent 风格弹一个只有确认按钮的提示框（替代 ``QMessageBox.information``）。"""

    from krok_helper.config import APP_TITLE
    from krok_helper.localization import bind_text
    from krok_helper.media_tools_ui import offer_media_tools

    if offer_media_tools(parent, text):
        return

    box = HostFluentMessageDialog(title or APP_TITLE, text, parent)
    bind_text(box.yesButton.setText, "Dialogs", yes_text)
    box.cancelButton.hide()
    show_modeless_dialog(box)


def show_fluent_error(parent, text: str, *, title: str = "", yes_text: str = "确定") -> None:
    """以 Fluent 风格弹一个报错框（替代 ``QMessageBox.critical``）。

    走 :func:`show_modeless_dialog`：**不加遮罩、不开 Qt 模态、也不起嵌套事件
    循环**。带遮罩的 ``MessageBox`` 在工作台的堆叠页层级里会盖住内容并吃掉鼠标
    事件，整个界面看着就像卡死了；嵌套循环则会让调用方停在原地。报错本身只是
    告知，调用处一般紧接着 ``return``，不需要等用户点确认。
    """

    show_fluent_info(parent, text, title=title, yes_text=yes_text)


def show_fluent_warning(parent, text: str, *, title: str = "", yes_text: str = "确定") -> None:
    """以 Fluent 风格弹一个警告框（替代 ``QMessageBox.warning``）。"""

    show_fluent_error(parent, text, title=title, yes_text=yes_text)


def ask_fluent_confirm(
    parent,
    text: str,
    *,
    title: str = "",
    yes_text: str,
    cancel_text: str = "取消",
) -> bool:
    """以 Fluent 风格弹确认框（替代 ``QMessageBox.question``）；点 ``yes_text`` 返回 True。"""

    from krok_helper.config import APP_TITLE
    from krok_helper.localization import bind_text

    box = HostFluentMessageDialog(title or APP_TITLE, text, parent)
    bind_text(box.yesButton.setText, "Dialogs", yes_text)
    bind_text(box.cancelButton.setText, "Dialogs", cancel_text)
    return bool(box.exec())
