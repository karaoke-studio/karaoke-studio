"""qfluentwidgets host compatibility regressions."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6 import sip  # noqa: E402
from PyQt6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402
from qfluentwidgets import PushButton, RoundMenu  # noqa: E402
from qfluentwidgets.components.widgets.menu import (  # noqa: E402
    MenuAnimationManager,
    MenuAnimationType,
)
from qfluentwidgets.components.widgets.tool_tip import ToolTipFilter  # noqa: E402

from krok_helper.qfluent_compat import (  # noqa: E402
    apply_qfluent_menu_lifetime_patch,
    apply_qfluent_tooltip_parent_patch,
    install_fluent_tooltip,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def test_deleted_menu_animation_callback_is_ignored(qapp):
    apply_qfluent_menu_lifetime_patch()
    callback = MenuAnimationManager._updateMenuViewport
    assert getattr(callback, "_krok_menu_lifetime_safe", False)

    menu = RoundMenu()
    manager = MenuAnimationManager.make(menu, MenuAnimationType.DROP_DOWN)
    menu.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(menu)

    # This is the exact late valueChanged callback that crashed the process.
    manager._updateMenuViewport()


def test_qfluent_menu_lifetime_patch_is_idempotent():
    apply_qfluent_menu_lifetime_patch()
    callback = MenuAnimationManager._updateMenuViewport
    apply_qfluent_menu_lifetime_patch()
    assert MenuAnimationManager._updateMenuViewport is callback


def test_qfluent_tooltip_filter_uses_parentless_popup(qapp):
    apply_qfluent_tooltip_parent_patch()
    callback = ToolTipFilter._createToolTip
    assert getattr(callback, "_krok_parentless_tooltip", False)

    button = PushButton("删除")
    button.setToolTip("从列表删除当前视频")
    tooltip_filter = ToolTipFilter(button)
    tooltip = tooltip_filter._createToolTip()
    margins = tooltip.layout().contentsMargins()

    assert tooltip.parent() is None
    assert tooltip.text() == "从列表删除当前视频"
    assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (5, 3, 5, 7)
    assert tooltip.shadowEffect.blurRadius() == 9
    assert tooltip.shadowEffect.offset().y() == 2
    padding = tooltip.containerLayout.contentsMargins()
    assert (padding.left(), padding.top(), padding.right(), padding.bottom()) == (12, 8, 12, 8)


def test_workbench_tooltip_reuses_one_text_style_for_multiline_hints(qtbot):
    from PyQt6.QtCore import Qt
    from krok_helper.qfluent_compat import _WorkbenchToolTip

    tip = _WorkbenchToolTip("新建角色")
    qtbot.addWidget(tip)
    tip.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    tip.show()
    initial = tip.size()
    font = tip.label.font()
    for text in ("Hi-Res 混流\n音视频混流导出", "A\nB\nC", "新建角色"):
        tip.setText(text)
        assert tip.label.text() == text
        assert tip.label.font() == font
        assert tip.label.width() >= tip.label.sizeHint().width()
        assert tip.label.height() >= tip.label.sizeHint().height()
        if "\n" in text:
            assert tip.height() > initial.height()
    assert tip.size() == initial


def test_fluent_tooltips_restart_delay_for_each_adjacent_widget(qapp):
    first = PushButton("一")
    second = PushButton("二")
    first.setToolTip("第一个提示")
    second.setToolTip("第二个提示")
    first_filter = install_fluent_tooltip(first, show_delay=300)
    second_filter = install_fluent_tooltip(second, show_delay=300)

    assert first_filter is install_fluent_tooltip(first, show_delay=300)
    assert first_filter is not second_filter

    QApplication.sendEvent(first, QEvent(QEvent.Type.Enter))
    assert first_filter.timer.isActive()
    first_filter.showToolTip()
    QApplication.sendEvent(first, QEvent(QEvent.Type.Leave))
    QApplication.sendEvent(second, QEvent(QEvent.Type.Enter))

    # Moving directly from a visible tooltip to its neighbour starts that
    # neighbour's own complete delay instead of inheriting Qt's global
    # "recent tooltip" fast path.
    assert second_filter.timer.isActive()
    assert second_filter.timer.remainingTime() > 0
    assert second_filter._tooltip is not None
    assert not second_filter._tooltip.isVisible()


def test_delayed_tooltip_requires_visible_hover_owner_and_expires(qtbot, monkeypatch):
    owner = PushButton("颜色")
    qtbot.addWidget(owner)
    owner.setToolTip("左右调整色相")
    hover = install_fluent_tooltip(owner, show_delay=10)

    def enter():
        QApplication.sendEvent(owner, QEvent(QEvent.Type.Enter))
        qtbot.waitUntil(lambda: not hover.timer.isActive())

    monkeypatch.setattr(QApplication, "widgetAt", lambda pos: owner)
    enter()
    assert not hover._tooltip.isVisible()
    owner.show()
    enter()
    assert hover._tooltip.isVisible() and hover._tooltip.timer.isActive()
    hover.hideToolTip()
    owner.setToolTipDuration(60)
    enter()
    assert hover._tooltip.duration() == 60
    qtbot.waitUntil(lambda: not hover._tooltip.isVisible())
    monkeypatch.setattr(QApplication, "widgetAt", lambda pos: None)
    enter()
    assert not hover._tooltip.isVisible()


@pytest.mark.parametrize("up", [True, False])
def test_combo_menu_motion_follows_the_available_side(qtbot, monkeypatch, up):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtGui import QAction
    from krok_helper import qfluent_compat
    from krok_helper.ui_kit import StyledComboBox

    # Each parallel worker needs the same menu cleanup guard as the workbench.
    apply_qfluent_menu_lifetime_patch()
    qfluent_compat.apply_qfluent_popup_dwm_patch()
    monkeypatch.setattr(qfluent_compat, "can_animate", lambda w: True)
    owner = StyledComboBox()
    qtbot.addWidget(owner)
    owner.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    owner.resize(160, 32)
    available = owner.screen().availableGeometry()
    owner.move(available.center().x(), available.bottom() - 55 if up else available.top() + 40)
    owner.show()
    menu = owner._createComboMenu()
    menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    for text in ("A", "B", "C"):
        menu.addAction(QAction(text, menu))
    anchor = owner.mapToGlobal(QPoint(0, 0 if up else owner.height()))
    menu.exec(anchor, aniType=MenuAnimationType.PULL_UP if up else MenuAnimationType.DROP_DOWN)
    animation = menu.aniManager.ani
    assert animation.duration() == 120
    assert (animation.startValue().y() > animation.endValue().y()) == up
    assert (animation.endValue().y() < owner.mapToGlobal(QPoint()).y()) == up
    menu.close()


def test_tooltip_reentry_reverses_the_fade_and_restarts_timeout(qtbot, monkeypatch):
    from PyQt6.QtCore import QAbstractAnimation, Qt
    from krok_helper import qfluent_compat

    monkeypatch.setattr(qfluent_compat, "can_animate", lambda w: True)
    tip = qfluent_compat._WorkbenchToolTip("Test")
    qtbot.addWidget(tip)
    tip.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    tip.setDuration(60)
    tip.show()
    assert tip.opacityAni.duration() == 100
    tip.opacityAni.setCurrentTime(55)
    tip.hide()
    assert tip.opacityAni.direction() == QAbstractAnimation.Direction.Backward
    assert not tip.timer.isActive()
    tip.show()
    assert tip.opacityAni.direction() == QAbstractAnimation.Direction.Forward
    assert tip.opacityAni.currentTime() == 55 and tip.timer.isActive()
    qtbot.waitUntil(lambda: not tip.isVisible())
    assert not tip.timer.isActive()


def test_stylesheet_cache_tracks_live_theme_fonts_and_accent(qapp, monkeypatch):
    from PyQt6.QtGui import QColor
    from qfluentwidgets.common import style_sheet as sheets
    from krok_helper.qfluent_compat import apply_qfluent_stylesheet_cache

    apply_qfluent_stylesheet_cache()
    render = sheets.renderQss
    apply_qfluent_stylesheet_cache()
    assert sheets.renderQss is render
    config = sheets.qconfig
    read = config.get
    fonts = ["Example A"]
    color = QColor("#2288CC")

    def setting(item):
        if item is config._cfg.themeColor:
            return color
        if item is config.fontFamilies:
            return fonts
        return read(item)

    monkeypatch.setattr(config, "get", setting)
    template = "color: --ThemeColorPrimary; font-family: --FontFamilies;"
    for dark in (False, True):
        monkeypatch.setattr(sheets, "isDarkTheme", lambda: dark)
        for name, rgb in (("Example A", "#2288CC"), ("Example B", "#2288CC"), ("Example B", "#B23C41")):
            fonts[0] = name
            color = QColor(rgb)
            expected = f"color: {sheets.ThemeColor.PRIMARY.name()}; font-family: '{name}';"
            assert render(template) == expected
            assert render(template + " border: none;") == expected + " border: none;"


def test_dynamic_styles_are_shared_and_outlive_collected_wrappers(qapp):
    import gc

    from PyQt6.QtWidgets import QWidget
    from qfluentwidgets import PlainTextEdit
    from qfluentwidgets.common import style_sheet as sheets
    from krok_helper.qfluent_compat import apply_qfluent_dynamic_style_patch

    factory = sheets.QStyleFactory
    apply_qfluent_dynamic_style_patch()
    assert sheets.QStyleFactory is factory
    assert factory.create("no such style") is None
    style = factory.create("fusion")
    assert factory.create("fusion") is style
    assert not sip.ispyowned(style)

    # The unpolished editor outlives its wrappers until the deferred delete.
    holder = QWidget()
    editor = PlainTextEdit(holder)
    editor.cycle = holder.cycle = [holder, editor]
    holder.deleteLater()
    del holder, editor
    gc.collect()
    qapp.processEvents()

    # A replaced application takes its styles along; the next one gets a new style.
    sip.delete(style)
    assert not sip.isdeleted(factory.create("fusion"))


@pytest.mark.parametrize("ratio", [1.0, 1.25, 1.5, 2.0])
@pytest.mark.parametrize("origin", [(3, 4), (3.5, 4.25), (7.375, 2.875)])
def test_icon_cache_paints_like_the_svg_renderer(qapp, ratio, origin):
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QColor, QImage, QPainter
    from PyQt6.QtSvg import QSvgRenderer
    from qfluentwidgets import FluentIcon
    from qfluentwidgets.common import icon as icons

    from krok_helper.qfluent_compat import apply_qfluent_icon_cache

    apply_qfluent_icon_cache()
    colored = icons.writeSvg(FluentIcon.EDIT.path(), fill="#D64545").encode()
    rect = QRectF(origin[0], origin[1], 16, 16)

    def paint(draw, svg) -> QImage:
        image = QImage(round(32 * ratio), round(32 * ratio), QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        image.fill(QColor(250, 250, 250))
        painter = QPainter(image)
        draw(svg, painter, rect)
        painter.end()
        return image

    for svg in (FluentIcon.SYNC.path(), colored):
        expected = paint(lambda icon, painter, r: QSvgRenderer(icon).render(painter, r), svg)
        actual = paint(icons.drawSvgIcon, svg)
        assert actual.size() == expected.size()
        worst = max(
            abs(getattr(actual.pixelColor(x, y), part)() - getattr(expected.pixelColor(x, y), part)())
            for x in range(actual.width()) for y in range(actual.height())
            for part in ("red", "green", "blue")
        )
        assert worst <= 2


def test_icon_cache_reuses_written_svg_and_falls_back_for_rotation(qapp):
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QImage, QPainter
    from qfluentwidgets import FluentIcon
    from qfluentwidgets.common import icon as icons

    from krok_helper.qfluent_compat import apply_qfluent_icon_cache

    apply_qfluent_icon_cache()
    draw = icons.drawSvgIcon
    apply_qfluent_icon_cache()
    assert icons.drawSvgIcon is draw
    path = FluentIcon.EDIT.path()
    assert icons.writeSvg(path, fill="#123456") is icons.writeSvg(path, fill="#123456")
    assert "#123456" in icons.writeSvg(path, fill="#123456")

    image = QImage(40, 40, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.translate(20, 20)
    painter.rotate(45)
    icons.drawSvgIcon(path, painter, QRectF(-8, -8, 16, 16))
    painter.end()
    assert any(image.pixelColor(x, y).alpha() for x in range(40) for y in range(40))
