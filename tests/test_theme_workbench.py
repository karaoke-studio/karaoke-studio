from __future__ import annotations

from types import SimpleNamespace

import pytest

from krok_helper.settings import (
    AppSettings,
    UI_THEME_AUTO,
    UI_THEME_DARK,
    UI_THEME_LIGHT,
)
from krok_helper import theme_workbench


@pytest.mark.parametrize(
    ("setting", "is_dark", "expected_mode", "expected_fluent_theme"),
    [
        (
            UI_THEME_AUTO,
            True,
            theme_workbench.ThemeMode.AUTO,
            True,
        ),
        (
            UI_THEME_AUTO,
            False,
            theme_workbench.ThemeMode.AUTO,
            False,
        ),
        (
            UI_THEME_DARK,
            True,
            theme_workbench.ThemeMode.DARK,
            True,
        ),
        (
            UI_THEME_LIGHT,
            False,
            theme_workbench.ThemeMode.LIGHT,
            False,
        ),
    ],
)
def test_apply_settings_theme_always_syncs_fluent_theme(
    monkeypatch,
    setting,
    is_dark,
    expected_mode,
    expected_fluent_theme,
) -> None:
    fake_theme = SimpleNamespace(
        mode=theme_workbench.ThemeMode.AUTO,
        is_dark=is_dark,
    )
    calls = []
    monkeypatch.setattr(theme_workbench, "theme", fake_theme)
    monkeypatch.setattr(
        theme_workbench,
        "_sync_fluent_theme",
        calls.append,
    )

    theme_workbench.apply_settings_theme(AppSettings(ui_theme=setting))

    assert fake_theme.mode is expected_mode
    assert calls == [expected_fluent_theme]


def test_detach_fluent_qss_survives_theme_reapply() -> None:
    """注销托管后，Fluent 主题刷新不得再覆盖自绘 QSS。

    对照组（未注销）复现的正是波形对齐素材卡片的老 bug：``setTheme``
    立即重写可见控件、并给隐藏控件打 ``dirty-qss`` 留到首次 paint 重写。
    """
    from qfluentwidgets import Theme, ToolButton, setTheme, qconfig

    original_theme = qconfig.themeMode.value
    custom = "ToolButton { background: #FFF0F3; }"

    managed = ToolButton()
    managed.setStyleSheet(custom)
    detached = ToolButton()
    detached.setStyleSheet(custom)
    theme_workbench.detach_fluent_qss(detached)

    try:
        setTheme(Theme.DARK, lazy=False)
        assert managed.styleSheet() != custom  # 对照组：被 Fluent 抹掉
        assert detached.styleSheet() == custom

        setTheme(Theme.LIGHT, lazy=True)
        assert detached.styleSheet() == custom
        assert not detached.property("dirty-qss")
    finally:
        setTheme(original_theme, lazy=False)
        managed.deleteLater()
        detached.deleteLater()


@pytest.mark.parametrize("dark", [False, True])
@pytest.mark.parametrize("scope", ["application", "parent"])
def test_progress_bar_styles_do_not_flatten_progress_rings(qapp, monkeypatch, dark, scope):
    from PyQt6.QtCore import QSize
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QProgressBar, QVBoxLayout, QWidget
    from qfluentwidgets import ProgressBar, ProgressRing

    monkeypatch.setattr(theme_workbench, "palette", lambda: theme_workbench.WorkbenchPalette(dark))
    original_qss = qapp.styleSheet()
    host = QWidget()
    layout = QVBoxLayout(host)
    from krok_helper.ui_motion import TaskProgressBar
    bars = [QProgressBar(host), ProgressBar(host), TaskProgressBar(host)]
    rings = [ProgressRing(host, useAni=False), ProgressRing(host, useAni=False)]
    for ring, size in zip(rings, (48, 100)):
        ring.setFixedSize(size, size)
        ring.setCustomBarColor(QColor("#ff5470"), QColor("#ff5470"))
    for widget in [*bars, *rings]:
        widget.setValue(100)
        layout.addWidget(widget)
    try:
        host.show()
        # Style installation and subsequent repolish both used to turn a 48px
        # ring into a 10px strip, despite its earlier setFixedSize(48, 48).
        for _ in range(2):
            qss = theme_workbench.build_app_qss()
            (qapp if scope == "application" else host).setStyleSheet(qss)
            qapp.processEvents()
            for bar in bars:
                assert bar.height() == 10
            bar_image = bars[0].grab().toImage()
            assert bar_image.pixelColor(bar_image.width() // 4, bar_image.height() // 2) == QColor(
                theme_workbench.palette().progress_chunk
            )
            for ring, size in zip(rings, (48, 100)):
                assert ring.size() == QSize(size, size)
                image = ring.grab().toImage()
                points = [(x, y) for y in range(image.height()) for x in range(image.width())
                          if (color := image.pixelColor(x, y)).red() > 200
                          and color.green() < 140 and color.blue() < 180]
                assert points
                # Check the painted circle, not only its widget's geometry.
                assert max(x for x, _ in points) - min(x for x, _ in points) >= image.width() - 3
                assert max(y for _, y in points) - min(y for _, y in points) >= image.height() - 3
    finally:
        host.close()
        host.deleteLater()
        qapp.setStyleSheet(original_qss)


def test_hidden_styles_wait_for_show_and_apply_only_latest_theme(qapp, monkeypatch):
    from PyQt6.QtCore import QObject, pyqtSignal
    from PyQt6.QtWidgets import QLabel

    class FakeTheme(QObject):
        changed = pyqtSignal()
        is_dark = False

    fake = FakeTheme()
    monkeypatch.setattr(theme_workbench, "theme", fake)
    label = QLabel("test")
    calls = []

    def style():
        calls.append(fake.is_dark)
        return f"color: {theme_workbench.palette().text_primary};"

    theme_workbench.themed(label, style)
    for dark in (True, False, True):
        fake.is_dark = dark
        fake.changed.emit()
        qapp.processEvents()
    assert calls == [False]
    label.show()
    assert calls == [False, True]
    assert theme_workbench.palette().text_primary in label.styleSheet()
    fake.is_dark = False
    fake.changed.emit()
    qapp.processEvents()
    assert calls == [False, True, False]
    label.close()


@pytest.mark.parametrize("dark", [False, True])
def test_native_titlebar_tracks_shell_colors_and_respects_high_contrast(qapp, monkeypatch, dark):
    import ctypes
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QMainWindow

    p = theme_workbench.WorkbenchPalette(dark)
    monkeypatch.setattr(theme_workbench, "palette", lambda: p)
    contrast = Qt.ContrastPreference.NoPreference
    hints = SimpleNamespace(contrastPreference=lambda: contrast)
    app = SimpleNamespace(
        platformName=lambda: "windows",
        styleHints=lambda: SimpleNamespace(accessibility=lambda: hints),
    )
    monkeypatch.setattr(theme_workbench, "QGuiApplication", app)
    attrs = {}

    def set_attribute(hwnd, attr, data, size):
        assert hwnd.value == int(window.winId())
        assert size == 4
        attrs[attr] = ctypes.cast(data, ctypes.POINTER(ctypes.c_uint32)).contents.value
        return 0

    dwm = SimpleNamespace(DwmSetWindowAttribute=set_attribute)
    if not hasattr(ctypes, "windll"):
        monkeypatch.setattr(ctypes, "windll", SimpleNamespace(), raising=False)
    monkeypatch.setattr(ctypes.windll, "dwmapi", dwm, raising=False)
    window = QMainWindow()
    theme_workbench.sync_shell_titlebar(window)
    assert window.windowHandle() is None
    assert not attrs
    window.show()
    try:
        theme_workbench.sync_shell_titlebar(window)
        assert attrs[20] == int(dark)
        for attr, expected in [(35, p.shell_bg), (36, p.text_primary)]:
            assert attrs[attr].to_bytes(4, "little")[:3] == bytes(QColor(expected).getRgb()[:3])

        contrast = Qt.ContrastPreference.HighContrast
        theme_workbench.sync_shell_titlebar(window)
        assert attrs == {20: 0, 35: 0xFFFFFFFF, 36: 0xFFFFFFFF}
    finally:
        window.close()


def test_shell_and_subtitle_container_change_without_replacing_sheets(qapp):
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QFrame, QLabel, QLineEdit, QMainWindow, QWidget
    from krok_helper.subtitle_render.frontend.widgets.theme import themed_container

    theme = theme_workbench.theme
    initial = theme.mode
    window = QMainWindow()
    root = QWidget()
    root.setObjectName("AppRoot")
    window.setCentralWidget(root)
    page = QWidget(root)
    label = QLabel("normal", page)
    disabled = QLabel("disabled", page)
    disabled.setEnabled(False)
    edit = QLineEdit(page)
    card = QFrame(root)
    card.setProperty("cardWidget", True)
    panel = QWidget(root)
    panel.setObjectName("Panel")
    themed_container(panel, lambda attr, p: f"#Panel{attr} {{ background: {p.panel_bg}; }}")

    def prepare():
        window.setProperty("workbenchDark", theme.is_dark)

    prepare()
    theme.changing.connect(prepare)
    theme_workbench.install_shell_palette()
    shell_qss = theme_workbench.build_shell_qss()
    panel_qss = panel.styleSheet()
    window.setStyleSheet(shell_qss)
    try:
        window.show()
        qapp.processEvents()
        for mode in (theme_workbench.ThemeMode.DARK, theme_workbench.ThemeMode.LIGHT):
            panel.hide()
            theme.mode = mode
            panel.show()
            qapp.processEvents()
            p = theme_workbench.palette()
            assert window.styleSheet() == shell_qss
            assert panel.styleSheet() == panel_qss
            assert root.palette().window().color() == QColor(p.shell_bg)
            assert page.palette().window().color() == QColor(p.shell_bg)
            assert label.palette().windowText().color() == QColor(p.text_primary)
            assert disabled.palette().windowText().color() == QColor(p.text_disabled)
            assert edit.palette().base().color() == QColor(p.input_bg)
            assert edit.palette().text().color() == QColor(p.text_primary)
            assert card.palette().window().color() == QColor(p.card_bg)
            assert panel.palette().window().color() == QColor(p.panel_bg)
    finally:
        theme.changing.disconnect(prepare)
        window.close()
        theme.set_palette_customizer(None)
        theme.mode = initial


def test_switcher_reuses_tinted_icons_until_foreground_changes(qapp, monkeypatch):
    from PyQt6.QtGui import QIcon
    from krok_helper import workspace_switcher

    colors = []

    def tint(*, color):
        colors.append(color.name())
        return QIcon()

    switcher = workspace_switcher.WorkspaceSwitcher()
    item = switcher.addItem("a", "A", icon=SimpleNamespace(icon=tint))
    for dark in (False, True):
        p = theme_workbench.WorkbenchPalette(dark)
        monkeypatch.setattr(workspace_switcher, "palette", lambda: p)
        item.grab()
        item.grab()
    assert colors == [theme_workbench.WorkbenchPalette(dark).on_accent.lower() for dark in (False, True)]


def test_switcher_interrupts_slides_and_caches_both_icon_colors(qtbot, monkeypatch):
    from PyQt6.QtCore import QAbstractAnimation, QRectF, Qt
    from PyQt6.QtGui import QIcon
    from krok_helper import workspace_switcher

    monkeypatch.setattr(workspace_switcher, "can_animate", lambda widget: widget.isVisible())
    colors = []

    def tint(*, color):
        colors.append(color.name())
        return QIcon()

    switcher = workspace_switcher.WorkspaceSwitcher()
    qtbot.addWidget(switcher)
    switcher.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    first = switcher.addItem("a", "A", icon=SimpleNamespace(icon=tint))
    switcher.addItem("b", "B")
    switcher.show()
    switcher.grab()
    switcher.setCurrentItem("b")
    assert switcher._current_thumb_rect() == QRectF(first.geometry())
    for ms in (15, 20, 25):
        switcher._animation.setCurrentTime(ms)
        switcher.grab()
    assert len(colors) == 2
    midway = switcher._current_thumb_rect()
    switcher.setCurrentItem("a")
    assert switcher._current_thumb_rect() == midway
    switcher.hide()
    assert switcher._animation.state() == QAbstractAnimation.State.Stopped
    assert switcher._current_thumb_rect() == QRectF(first.geometry())


def test_existing_eyedropper_icon_tracks_theme_and_scale(qapp, monkeypatch):
    from PyQt6.QtCore import QSize
    from PyQt6.QtGui import QColor
    from krok_helper.subtitle_render.frontend.properties.color_controls import _eyedropper_icon

    icon = _eyedropper_icon()
    for dark, scale in ((False, 1.0), (True, 1.0), (True, 2.0), (False, 2.0)):
        p = theme_workbench.WorkbenchPalette(dark)
        monkeypatch.setattr(theme_workbench, "palette", lambda: p)
        image = icon.pixmap(QSize(16, 16), scale).toImage()
        assert image.width() == 16 * scale
        pixels = (image.pixelColor(x, y) for x in range(image.width()) for y in range(image.height()))
        assert any(color == QColor(p.text_primary) for color in pixels)


def test_language_menu_and_open_message_use_current_theme(qapp, monkeypatch):
    from PyQt6.QtGui import QColor
    from qfluentwidgets import CheckableMenu
    from krok_helper.gui_qt import KrokHelperQtApp
    from krok_helper.qfluent_compat import HostFluentMessageDialog

    theme = theme_workbench.theme
    initial = theme.mode
    monkeypatch.setattr(HostFluentMessageDialog, "_ensure_active", lambda self: None)
    dialog = HostFluentMessageDialog("Title", "Content")
    try:
        dialog.show()
        for mode in (theme_workbench.ThemeMode.DARK, theme_workbench.ThemeMode.LIGHT):
            theme.mode = mode
            qapp.processEvents()
            p = theme_workbench.palette()
            selected = []
            opened = []
            monkeypatch.setattr(CheckableMenu, "exec", lambda menu, pos: opened.append(menu))
            host = SimpleNamespace(language_button=dialog.yesButton, settings=AppSettings(ui_language="ja_JP"),
                                   set_ui_language=selected.append)
            KrokHelperQtApp._open_language_menu(host)
            menu, = opened
            menu.ensurePolished()
            assert [a.data() for a in menu.actions() if a.isChecked()] == ["ja_JP"]
            next(a for a in menu.actions() if a.data() == "en_US").trigger()
            assert selected == ["en_US"]
            assert menu.view.palette().windowText().color() == QColor(p.text_primary)
            assert menu.view.palette().window().color() == QColor(p.card_bg)
            assert dialog.palette().window().color() == QColor(p.card_bg)
            assert dialog.contentLabel.palette().windowText().color() == QColor(p.text_secondary)
    finally:
        dialog.close()
        theme.mode = initial


def test_drop_panel_restyles_only_the_frame(qapp):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QWidget
    from krok_helper.subtitle_render.frontend.widgets.drop_panel import DropPanel

    class Content(QWidget):
        changes = 0

        def changeEvent(self, event):
            if event.type() == QEvent.Type.StyleChange:
                self.changes += 1
            super().changeEvent(event)

    panel = DropPanel(extensions={".sug"}, empty_title="test", empty_hint="")
    content = Content()
    panel.set_content(content)
    panel.show()
    qapp.processEvents()
    previous = content.changes
    try:
        panel._drag_state = "accept"
        panel._apply_panel_style()
        assert panel.frameWidth() == 2
        assert panel.palette().window().color() == QColor(theme_workbench.palette().table_row_hover)
        panel._drag_state = "idle"
        panel.set_populated(True)
        assert panel.frameWidth() == 1
        assert panel.palette().window().color() == QColor(theme_workbench.palette().card_bg)
        assert content.changes == previous
    finally:
        panel.close()


def test_empty_drop_hover_reverses_locally_and_yields_to_drag_and_content(qtbot, monkeypatch):
    from PyQt6.QtCore import QAbstractAnimation, QEvent, QPointF, Qt
    from PyQt6.QtGui import QEnterEvent
    from PyQt6.QtWidgets import QApplication
    from qfluentwidgets import FluentIcon
    from krok_helper import ui_motion
    from krok_helper.subtitle_render.frontend.widgets.drop_panel import DropPanel

    monkeypatch.setattr(ui_motion, "can_animate", lambda widget: widget.isVisible())
    panel = DropPanel(extensions={".lrc"}, empty_title="Test", empty_hint="", empty_icon=FluentIcon.DOCUMENT)
    qtbot.addWidget(panel)
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    panel.resize(480, 350)
    panel.show()
    QApplication.sendEvent(panel, QEvent(QEvent.Type.Leave))
    title = panel._title_label.geometry()
    stylesheet = panel.styleSheet()
    pos = QPointF(10, 10)
    QApplication.sendEvent(panel, QEnterEvent(pos, pos, pos))
    motion = panel._icon_label._lift
    assert motion.parent() is panel._icon_label
    assert panel._panel_style_spec()[1:3] == (1, "solid")
    motion.setCurrentTime(motion.duration() // 2)
    progress = motion.currentValue()
    QApplication.sendEvent(panel, QEvent(QEvent.Type.Leave))
    assert motion.direction() == QAbstractAnimation.Direction.Backward
    assert motion.currentValue() == progress
    QApplication.sendEvent(panel, QEnterEvent(pos, pos, pos))
    assert motion.direction() == QAbstractAnimation.Direction.Forward
    assert panel._title_label.geometry() == title
    for state in ("accept", "reject"):
        panel._drag_state = state
        panel._apply_panel_style()
        assert panel._panel_style_spec()[1:3] == (2, "dashed")
        assert motion.state() == QAbstractAnimation.State.Stopped
        assert motion.currentValue() == 0
        panel._drag_state = "idle"
        panel._apply_panel_style()
        motion.setCurrentTime(motion.duration() // 2)
    panel.set_populated(True)
    assert motion.state() == QAbstractAnimation.State.Stopped
    assert motion.currentValue() == 0
    panel.set_populated(False)
    panel.hide()
    assert panel._panel_state() == "empty"
    assert motion.state() == QAbstractAnimation.State.Stopped
    assert panel.styleSheet() == stylesheet


def test_pending_page_theme_refresh_runs_once_on_show(qapp):
    from PyQt6.QtWidgets import QWidget

    calls = []

    class Page(QWidget):
        def rerender_after_theme_change(self):
            calls.append(self.isVisible())

    page = Page()
    try:
        theme_workbench.refresh_page_when_visible(page)
        theme_workbench.refresh_page_when_visible(page)
        assert not calls
        page.show()
        assert calls == [True]
        page.hide()
        page.show()
        assert calls == [True]
        theme_workbench.refresh_page_when_visible(page)
        assert calls == [True, True]
    finally:
        page.close()
        page.deleteLater()


BLUE = theme_workbench.scheme_for_accent("blue")


def test_same_mode_scheme_reaches_native_fluent_and_hidden_pages(qapp):
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import QMainWindow, QProgressBar, QVBoxLayout, QWidget
    from qfluentwidgets import FluentIcon, LineEdit, PrimaryPushButton, TransparentToolButton, qconfig, themeColor
    from krok_helper.ui_kit import combo_box_view_qss
    from krok_helper.workflow_bar import WORKFLOW_STEPS, WorkflowStepper

    wb = theme_workbench
    theme = wb.theme
    initial, original = theme.mode, wb.color_scheme()
    customizer, accent = theme._palette_customizer, qconfig.get(qconfig.themeColor)
    wb.install_shell_palette()
    theme.mode = wb.ThemeMode.LIGHT
    window = QMainWindow()
    root = QWidget()
    root.setObjectName("AppRoot")
    window.setCentralWidget(root)
    layout = QVBoxLayout(root)
    steps = WorkflowStepper(WORKFLOW_STEPS)
    steps.setCurrentIndex(1)
    button = PrimaryPushButton("save")
    wb.style_primary_button(button)
    edit = LineEdit()
    wb.style_inset_edit(edit)
    settings = TransparentToolButton(FluentIcon.SETTING)
    settings.setObjectName("GlobalSettingsButton")
    wb.style_settings_button(settings)
    progress = QProgressBar()
    progress.setValue(100)
    progress.setTextVisible(False)
    for widget in (steps, button, edit, settings, progress):
        layout.addWidget(widget)
    window.setStyleSheet(wb.build_shell_qss())
    panel = QWidget(root)
    panel.setObjectName("AccentPanel")
    wb.themed_container(panel, lambda attr, p: f"#AccentPanel{attr} {{ background: {p.accent_subtle_bg}; }}")
    panel.hide()
    hidden = panel.styleSheet()
    shell = window.styleSheet()
    changes = []

    def prepare():
        window.setProperty("workbenchDark", theme.is_dark)
        changes.append(theme.is_dark)

    theme.changing.connect(prepare)
    try:
        window.show()
        qapp.processEvents()
        for mode in (wb.ThemeMode.LIGHT, wb.ThemeMode.DARK, wb.ThemeMode.AUTO):
            theme.mode = mode
            for scheme in (BLUE, wb.DEFAULT_SCHEME):
                dark = theme.is_dark
                expected = scheme.dark if dark else scheme.light
                edits = (theme.accent_primary, theme.accent_warning, wb.drop_card_palette("red"))
                changes.clear()
                wb.set_color_scheme(scheme)
                wb.set_color_scheme(scheme)
                qapp.processEvents()
                assert changes == [dark]
                assert theme.mode == mode
                assert window.styleSheet() == shell
                assert wb.build_shell_qss() == shell
                assert wb.palette().accent_primary == expected.primary
                assert qconfig.get(qconfig.themeColor) == QColor(expected.primary)
                assert themeColor().name() in button.styleSheet().lower()
                assert "stop:1 " + themeColor().name() in button.styleSheet().lower()
                assert wb.palette().input_bg in edit.styleSheet()
                assert expected.step_bg in settings.styleSheet()
                assert expected.subtle_bg in combo_box_view_qss()
                assert steps._items[1].title_label.palette().windowText().color() == QColor(expected.step_title)
                assert (theme.accent_primary, theme.accent_warning, wb.drop_card_palette("red")) == edits
                assert progress.palette().accent().color() == QColor(expected.primary)
                image = progress.grab().toImage()
                assert image.pixelColor(image.width() // 4, image.height() // 2) == QColor(expected.primary)
                assert panel.styleSheet() == hidden
                panel.show()
                qapp.processEvents()
                assert panel.palette().window().color() == QColor(expected.subtle_bg)
                assert panel.styleSheet().count("{") == 2
                hidden = panel.styleSheet()
                panel.hide()
    finally:
        theme.changing.disconnect(prepare)
        window.close()
        window.deleteLater()
        wb.set_color_scheme(original)
        theme.mode = initial
        theme.set_palette_customizer(customizer)
        qconfig.set(qconfig.themeColor, accent, save=False)


def test_scheme_recolors_existing_effect_and_mention_without_rewriting_text(qapp):
    from PyQt6.QtGui import QColor
    from qfluentwidgets import qconfig
    from krok_helper.bilibili_publish.mention_edit import MentionTextEdit
    from krok_helper.subtitle_render.domain.models import TimingChar, TimingLine, TimingTrack
    from krok_helper.subtitle_render.frontend.editor.lyrics_list import COL_EFFECT, LyricsPanel

    wb = theme_workbench
    theme = wb.theme
    original = wb.color_scheme()
    customizer, accent = theme._palette_customizer, qconfig.get(qconfig.themeColor)
    panel = LyricsPanel()
    panel.set_track(TimingTrack(lines=[
        TimingLine(chars=[TimingChar("歌", 0)], end_ms=500, wipe_reverse=True),
    ]))
    panel.resize(660, 200)
    panel.show()
    table = panel.table_widget
    item = table.item(0, COL_EFFECT)
    effect_text = item.text()

    def badge_background():
        qapp.processEvents()
        rect = table.visualItemRect(item)
        # 标签左侧的内边距里没有文字，取到的就是底色。
        image = table.viewport().grab(rect).toImage()
        ratio = image.devicePixelRatio()
        return image.pixelColor(round(14 * ratio), round(rect.height() / 2 * ratio))

    edit = MentionTextEdit()
    edit.setPlainText("Hi @Someone ")
    edit.set_known_mentions({"Someone": "42"})
    try:
        wb.set_color_scheme(BLUE)
        expected = QColor(wb.palette().accent_primary)
        assert badge_background() == QColor(wb.palette().accent_subtle_bg)
        assert table.item(0, COL_EFFECT) is item
        assert item.text() == effect_text
        edit.show()
        qapp.processEvents()
        assert edit.toPlainText() == "Hi @Someone "
        assert edit.mentions() == {"Someone": "42"}
        spans = edit.document().firstBlock().layout().formats()
        assert any(span.format.foreground().color() == expected for span in spans)
    finally:
        edit.close()
        edit.deleteLater()
        panel.close()
        panel.deleteLater()
        wb.set_color_scheme(original)
        theme.set_palette_customizer(customizer)
        qconfig.set(qconfig.themeColor, accent, save=False)


@pytest.mark.parametrize("key", [
    "red", "blue", "mint", "violet", "amber", "#ffffff", "#000000", "#777777",
    "#ffff00", "#00ff00", "#00ffff", "#ff00ff", "#0000ff",
])
def test_button_colors_keep_text_legible(key):
    from PyQt6.QtGui import QColor

    def brightness(value):
        color = QColor(value)
        assert color.isValid()
        rgb = [c / 255 for c in color.getRgb()[:3]]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return sum(w * c for w, c in zip((0.2126, 0.7152, 0.0722), linear))

    scheme = theme_workbench.scheme_for_accent(key)
    for p in (scheme.light, scheme.dark):
        for fill in (p.primary, p.search, p.hover, p.pressed):
            low, high = sorted([brightness(p.on_accent), brightness(fill)])
            assert (high + 0.05) / (low + 0.05) >= 4.5


def test_combined_appearance_request_and_startup_restore_apply_once(qapp):
    from qfluentwidgets import qconfig
    from PyQt6.QtGui import QColor

    wb = theme_workbench
    theme = wb.theme
    initial, original = theme.mode, wb.color_scheme()
    customizer, accent = theme._palette_customizer, qconfig.get(qconfig.themeColor)
    changes = []

    def record():
        changes.append((theme.is_dark, wb.palette().accent_primary))

    try:
        wb.install_shell_palette()
        wb.apply_appearance(AppSettings(ui_theme="light", ui_accent="red"))
        theme.changed.connect(record)
        prefs = AppSettings(ui_theme="dark", ui_accent="#123456")
        wb.apply_appearance(prefs)
        expected = wb.scheme_for_accent("#123456").dark.primary
        assert changes == [(True, expected)]
        wb.apply_appearance(prefs)
        assert changes == [(True, expected)]
        wb.apply_appearance(AppSettings(ui_theme="light", ui_accent="red"))
        wb.apply_settings_theme(prefs)
        assert qapp.palette().accent().color() == QColor(expected)
        assert qconfig.get(qconfig.themeColor) == QColor(expected)
        assert theme.mode == wb.ThemeMode.DARK
    finally:
        theme.changed.disconnect(record)
        wb.set_color_scheme(original, mode=initial)
        theme.set_palette_customizer(customizer)
        qconfig.set(qconfig.themeColor, accent, save=False)
