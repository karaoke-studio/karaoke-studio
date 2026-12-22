"""共用控件的血统。

``gui_qt`` 里 ``QComboBox`` / ``QPushButton`` 这些名字是 qfluentwidgets 的别名。
把控件搬进 ``ui_kit`` 时很容易顺手从 ``PyQt6.QtWidgets`` 导同名的原生类 ——
代码照跑、测试全绿，界面上却退回系统外观。这条测试就是拦它的。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from PyQt6.QtCore import QChar
from PyQt6.QtGui import QFont, QFontDatabase, QTextLayout
from qfluentwidgets import ComboBox
from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu

from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.ui_kit import StyledComboBox, WhiteComboBoxMenu
from krok_helper.ui_kit import configure_korean_font_fallback


def test_embedded_fluent_editors_fit_shell_and_keep_input(qtbot):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QMainWindow
    from qfluentwidgets import LineEdit
    from krok_helper.sug_compat import _patch_embedded_controls, fit_inline_values
    from krok_helper.theme_workbench import build_shell_qss
    from strange_uta_game.frontend.editor.line_detail_dialog import LineDetailDialog, Sentence
    from strange_uta_game.frontend.editor.timing.inline_edit_label import InlineEditableCaptionLabel
    from strange_uta_game.frontend.fluent_widgets import ThemedMenuLineEdit

    _patch_embedded_controls()
    host = QMainWindow()
    qtbot.addWidget(host)
    host.setStyleSheet(build_shell_qss())
    host.show()
    sentence = Sentence(singer_id="1")
    sentence.song_part = "Chorus"
    detail = LineDetailDialog(sentence, parent=host)
    assert isinstance(detail.edit_song_part, LineEdit)
    assert detail.edit_song_part.text() == "Chorus"

    speed = InlineEditableCaptionLabel("1.00x", host, edit_scale=100, edit_suffix="%")
    zoom = InlineEditableCaptionLabel("1000.0x", host)
    fit_inline_values(speed, zoom)
    for label, expected in ((zoom, "1000.0"), (speed, "100")):
        label.resize(label.minimumWidth(), 24)
        label.show()
        label.begin_edit()
        edit = label.editor
        assert isinstance(edit, ThemedMenuLineEdit)
        assert edit.text() == expected
        assert edit.sizeHint().height() <= edit.height()
        assert edit.fontMetrics().horizontalAdvance(expected) <= edit.width()
        with qtbot.waitSignal(label.value_committed) as committed:
            qtbot.keyClick(edit, Qt.Key.Key_Return)
        assert committed.args == [expected + ("%" if label is speed else "")]


def test_embedded_singer_menu_preserves_legacy_split_colors(qtbot, monkeypatch):
    from qfluentwidgets import RoundMenu
    from krok_helper.sug_compat import _patch_embedded_controls
    from strange_uta_game.backend.domain import Singer
    from strange_uta_game.frontend.singer.singer_interface import SingerEditDialog

    _patch_embedded_controls()
    source = Singer(name="Lead", group="A", color="#00aabb", split_colors=["#112233"])
    other = Singer(name="Solo", color="#334455")
    dialog = SingerEditDialog(existing_singers=[source, other])
    qtbot.addWidget(dialog)
    opened = []
    monkeypatch.setattr(RoundMenu, "exec", lambda menu, pos: opened.append(menu))
    dialog._btn_load_color.click()
    menu, = opened
    assert "Lead" in menu.actions()[0].text()
    assert not menu.actions()[0].icon().isNull()
    menu.actions()[0].trigger()
    assert dialog.get_data()["color_mode"] == "split"
    assert dialog._all_split_colors() == ["#00aabb", "#112233"]
    dialog._split_colors[0] = "#777777"
    assert source.split_colors == ["#112233"]
    menu.actions()[1].trigger()
    assert dialog.get_data()["color_mode"] == "solid"
    assert dialog._all_split_colors() == ["#334455"]


def test_embedded_dictionary_uses_fluent_inputs_and_keeps_editable_entries(qtbot, monkeypatch):
    from PyQt6.QtCore import Qt
    from qfluentwidgets import LineEdit, TableWidget
    from krok_helper.sug_compat import _patch_embedded_controls
    from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import FluentTextInputDialog
    from strange_uta_game.frontend.settings.network_dictionary_dialog import NetworkDictionaryDialog

    _patch_embedded_controls()
    sources = NetworkDictionaryDialog({"sources": []}, cache_path=None)
    qtbot.addWidget(sources)
    responses = iter(["Demo", None, "Demo", "https://example.com/"])

    def respond(dialog):
        assert isinstance(dialog.control, LineEdit)
        response = next(responses)
        if response is None:
            return dialog.DialogCode.Rejected
        dialog.control.setText(response)
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(FluentTextInputDialog, "exec", respond)
    sources._on_add_source()
    assert not sources._doc["sources"]
    sources._on_add_source()
    table = sources._table
    assert isinstance(table, TableWidget)
    assert table.rowCount() == 1
    assert table.item(0, 1).text() == "Demo"
    assert table.item(0, 2).text() == "https://example.com/"
    table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    table.item(0, 1).setText("Edited")
    sources._collect_table_into_doc()
    assert sources._doc["sources"][0]["name"] == "Edited"
    assert not sources._doc["sources"][0]["enabled"]


def test_styled_combo_box_is_a_fluent_combo() -> None:
    assert issubclass(StyledComboBox, ComboBox)


def test_white_combo_menu_is_a_fluent_menu() -> None:
    assert issubclass(WhiteComboBoxMenu, ComboBoxMenu)


@pytest.mark.parametrize("primary", [False, True])
def test_button_motion_reverses_and_stops_without_restyling(qtbot, monkeypatch, primary):
    from PyQt6.QtCore import QAbstractAnimation, QEvent, QPointF, Qt
    from PyQt6.QtGui import QEnterEvent
    from PyQt6.QtWidgets import QApplication
    from krok_helper import ui_motion

    monkeypatch.setattr(ui_motion, "can_animate", lambda w: w.isEnabled() and w.isVisible())
    button = (ui_motion.PrimaryActionButton if primary else ui_motion.ActionButton)("Test")
    qtbot.addWidget(button)
    button.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    button.show()
    style = button.styleSheet()
    size = button.size()
    idle = button.grab().toImage()
    pos = QPointF(5, 5)
    QApplication.sendEvent(button, QEnterEvent(pos, pos, pos))
    animation = button._hover_animation
    animation.setCurrentTime(animation.duration() // 2)
    progress = button.hover_progress()
    assert 0 < progress < 1
    assert button.grab().toImage() != idle
    QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
    assert animation.direction() == QAbstractAnimation.Direction.Backward
    assert button.hover_progress() == progress
    button.setEnabled(False)
    assert animation.state() == QAbstractAnimation.State.Stopped
    assert button.hover_progress() == 0
    button.setEnabled(True)
    button._set_hover(True)
    button.hide()
    assert animation.state() == QAbstractAnimation.State.Stopped
    assert button.hover_progress() == 0
    assert button.styleSheet() == style and button.size() == size


def test_progress_retargets_without_lagging_reported_values(qtbot, monkeypatch):
    from PyQt6.QtCore import QAbstractAnimation, Qt
    from krok_helper import ui_motion

    monkeypatch.setattr(ui_motion, "can_animate", lambda w: w.isVisible())
    bar = ui_motion.TaskProgressBar()
    qtbot.addWidget(bar)
    bar.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    bar.setRange(0, 1000)
    bar.show()
    seen = []
    bar.valueChanged.connect(seen.append)
    bar.setValue(500)
    bar.ani.setCurrentTime(40)
    midway = bar.val
    assert 0 < midway < 500 and bar.value() == 500
    bar.setValue(800)
    assert bar.val == midway and seen == [500, 800]
    bar.setValue(0)
    assert bar.val == 0 and bar.ani.state() == QAbstractAnimation.State.Stopped
    bar.setValue(600)
    bar.hide()
    assert bar.val == 600 and bar.ani.state() == QAbstractAnimation.State.Stopped
    bar.setValue(950)
    assert bar.val == 950
    bar.show()
    bar.setValue(1000)
    bar.reset()
    assert bar.val == 0 and bar.ani.state() == QAbstractAnimation.State.Stopped


def test_task_color_retargets_and_finishes_when_hidden(qtbot, monkeypatch):
    from PyQt6.QtCore import QAbstractAnimation, Qt
    from PyQt6.QtGui import QColor
    from krok_helper import ui_motion
    from krok_helper.theme_workbench import palette

    monkeypatch.setattr(ui_motion, "can_animate", lambda w: w.isVisible())
    label = ui_motion.TaskStatusLabel()
    qtbot.addWidget(label)
    label.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    label.show()
    label.set_role("processing")
    label._color.setCurrentTime(70)
    midway = label.palette().windowText().color()
    assert midway not in (QColor(palette().text_secondary), QColor(palette().processing_text))
    label.set_role("success")
    assert label.palette().windowText().color() == midway
    label.hide()
    assert label._color.state() == QAbstractAnimation.State.Stopped
    assert label.palette().windowText().color() == QColor(palette().success_text)


def test_success_mark_is_temporary_and_never_intercepts_input(qtbot, monkeypatch):
    from PyQt6.QtCore import Qt
    from krok_helper import ui_motion

    monkeypatch.setattr(ui_motion, "can_animate", lambda w: w.isVisible())
    button = ui_motion.ActionButton("Copy")
    qtbot.addWidget(button)
    button.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    button.show()
    initial = button.grab().toImage()
    for _ in range(2):
        ui_motion.show_success(button)
    mark, = button.findChildren(ui_motion._SuccessMark)
    assert mark.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    mark._sequence.setCurrentTime(250)
    assert button.text() == "Copy" and button.grab().toImage() != initial
    mark._sequence.setCurrentTime(mark._sequence.duration())
    assert mark.isHidden() and button.grab().toImage() == initial
    ui_motion.show_success(button)
    button.hide()
    button.show()
    assert mark.isHidden()


def test_interface_fonts_preserve_size_weight_and_content_hinting(qapp):
    from PyQt6.QtWidgets import QGraphicsView, QLabel
    from krok_helper.ui_kit import build_app_ui_font, workbench_ui_fonts

    content_hinting = QFont().hintingPreference()
    fonts = workbench_ui_fonts()
    fonts.refresh()
    explicit = build_app_ui_font(point_size=11.5, bold=True)
    assert explicit.pointSizeF() == 11.5
    assert explicit.weight() == QFont.Weight.Bold
    assert explicit.hintingPreference() == (
        QFont.HintingPreference.PreferNoHinting if sys.platform == "win32"
        else QFont.HintingPreference.PreferFullHinting
    )
    assert fonts.interfaceFont.hintingPreference() == windows_ui_font(qapp.font()).hintingPreference()
    assert fonts.fixedFont.hintingPreference() == windows_ui_font(fonts.fixedFont).hintingPreference()

    view = QGraphicsView()
    label = QLabel("UI", view)
    label.setStyleSheet("font-size: 13px; font-weight: 500")
    view.ensurePolished()
    assert label.font().pixelSize() == 13
    assert label.font().weight() == QFont.Weight.Medium
    if sys.platform == "win32":
        assert label.font().hintingPreference() == windows_ui_font(label.font(), device=label).hintingPreference()
    assert view.viewport().font().hintingPreference() == content_hinting
    assert QFont().hintingPreference() == content_hinting
    view.close()


@pytest.fixture
def yahei_ui(qapp):
    if sys.platform != "win32":
        pytest.skip("Windows Microsoft YaHei UI required")
    family = "Microsoft YaHei UI"
    if family in QFontDatabase.families():
        yield family
        return
    path = Path(r"C:\Windows\Fonts\msyh.ttc")
    if not path.is_file():
        pytest.skip("Microsoft YaHei UI is not installed")
    font_id = QFontDatabase.addApplicationFont(str(path))
    assert family in QFontDatabase.applicationFontFamilies(font_id)
    try:
        yield family
    finally:
        QFontDatabase.removeApplicationFont(font_id)


def test_yahei_ui_uses_physical_size_for_symmetric_smoothing(yahei_ui):
    from PyQt6.QtGui import QImage

    font = QFont(yahei_ui)
    display = QImage(64, 64, QImage.Format.Format_RGB32)
    hint = QFont.HintingPreference
    # The Windows font's gasp v1 table requests symmetric smoothing above 21 ppem.
    for px, dpr, expected in (
        (21, 1.0, hint.PreferVerticalHinting),
        (22, 1.0, hint.PreferNoHinting),
        (18, 1.0, hint.PreferVerticalHinting),
        (18, 1.25, hint.PreferNoHinting),
    ):
        font.setPixelSize(px)
        display.setDevicePixelRatio(dpr)
        assert windows_ui_font(font, device=display).hintingPreference() == expected
    assert font.hintingPreference() == QFont().hintingPreference()


def test_symmetric_smoothing_respects_the_face_grid_fitting_preference(qapp, yahei_ui, monkeypatch):
    from PyQt6.QtGui import QImage

    if "Segoe UI" not in QFontDatabase.families():
        pytest.skip("requires the Windows Segoe UI font")
    display = QImage(64, 64, QImage.Format.Format_RGB32)
    display.setDevicePixelRatio(1.25)
    monkeypatch.setattr(qapp, "devicePixelRatio", lambda: 1.25)
    # Both faces request symmetric smoothing at 25 ppem. Only Segoe requests
    # symmetric grid fitting too, which DirectWrite keeps with Qt's default.
    for family, expected in (("Segoe UI", QFont.HintingPreference.PreferDefaultHinting),
                             (yahei_ui, QFont.HintingPreference.PreferNoHinting)):
        font = QFont(family)
        font.setPixelSize(20)
        assert windows_ui_font(font, device=display).hintingPreference() == expected
    # A 12 DIP Segoe label at 200% is still in its symmetric grid-fitting
    # range, but Qt's default raster mode depends on the logical size.
    display.setDevicePixelRatio(2.0)
    font = QFont("Segoe UI")
    font.setPixelSize(12)
    assert windows_ui_font(font, device=display).hintingPreference() == QFont.HintingPreference.PreferVerticalHinting


def test_small_japanese_settings_text_keeps_grid_fitting(qapp):
    from PyQt6.QtGui import QImage

    if sys.platform != "win32" or "Yu Gothic UI" not in QFontDatabase.families():
        pytest.skip("requires the Windows Yu Gothic UI font")
    display = QImage(64, 64, QImage.Format.Format_RGB32)
    display.setDevicePixelRatio(1.25)
    font = QFont("Yu Gothic UI")
    for px in (11, 14):
        font.setPixelSize(px)
        assert windows_ui_font(font, device=display).hintingPreference() == QFont.HintingPreference.PreferVerticalHinting


def test_ui_hinting_updates_on_screen_density_change(qapp, yahei_ui, monkeypatch):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QLabel
    from krok_helper.ui_kit import workbench_ui_fonts

    workbench_ui_fonts().refresh()
    label = QLabel("界面")
    label.setStyleSheet(f'font-family: "{yahei_ui}"; font-size: 18px; font-weight: 400')
    label.ensurePolished()
    for dpr, expected in ((1.0, QFont.HintingPreference.PreferVerticalHinting),
                          (1.25, QFont.HintingPreference.PreferNoHinting),
                          (1.0, QFont.HintingPreference.PreferVerticalHinting)):
        monkeypatch.setattr(label, "devicePixelRatioF", lambda ratio=dpr: ratio)
        qapp.sendEvent(label, QEvent(QEvent.Type.DevicePixelRatioChange))
        assert label.font().hintingPreference() == expected
        assert label.font().pixelSize() == 18
        assert label.font().weight() == QFont.Weight.Normal


def test_ui_hinting_follows_stylesheet_size_and_weight_without_pinning_them(qapp, yahei_ui):
    from PyQt6.QtWidgets import QLabel
    from krok_helper.ui_kit import workbench_ui_fonts

    workbench_ui_fonts().refresh()
    label = QLabel("UI")
    initial = label.font()
    for size, weight in ((32, 400), (12, 400), (12, 700), (32, 500), (12, 600), (12, 400)):
        label.setStyleSheet(f'font-family: "{yahei_ui}"; font-size: {size}px; font-weight: {weight}')
        label.ensurePolished()
        assert label.font().pixelSize() == size
        assert label.font().weight() == weight
        ppem = int(size * label.devicePixelRatioF() + 0.5)
        expected = (QFont.HintingPreference.PreferNoHinting if weight >= 600 or ppem > 21
                    else QFont.HintingPreference.PreferVerticalHinting)
        assert label.font().hintingPreference() == expected
    label.setStyleSheet("")
    assert label.font().weight() == initial.weight()
    assert label.font().pointSizeF() == initial.pointSizeF()
    assert label.font().families() == initial.families()

    explicit = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    explicit.setPointSizeF(15)
    explicit.setBold(True)
    label.setFont(explicit)
    label.setStyleSheet("font-size: 11px; font-weight: 400")
    assert label.font().hintingPreference() == windows_ui_font(label.font(), device=label).hintingPreference()
    label.setStyleSheet("")
    assert label.font().families() == explicit.families()
    assert label.font().pointSizeF() == 15
    assert label.font().bold()
    assert label.font().hintingPreference() == QFont.HintingPreference.PreferNoHinting


def test_styled_combo_box_uses_the_white_menu() -> None:
    """下拉面板的白底样式靠这个覆写生效。"""
    assert StyledComboBox._createComboMenu is not ComboBox._createComboMenu


def test_korean_fallback_overrides_competitor_but_preserves_primary_font() -> None:
    installed = QFontDatabase.families()
    competitor = next((f for f in ("NanumBarunGothic", "Source Han Sans SC", "Gulim", "Batang") if f in installed), None)
    if sys.platform != "win32" or competitor is None or not all(f in installed for f in ("Malgun Gothic", "Microsoft YaHei")):
        pytest.skip("Windows Korean and Chinese system fonts required")

    def faces(text, family="Microsoft YaHei", weight=QFont.Weight.Normal):
        layout = QTextLayout(text, QFont(family, 30, weight))
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(10000)
        layout.endLayout()
        return [(run.rawFont().familyName(), run.rawFont().styleName(), tuple(run.glyphIndexes())) for run in line.glyphRuns()]

    script = QChar.Script.Script_Hangul
    previous = QFontDatabase.applicationFallbackFontFamilies(script)
    try:
        QFontDatabase.setApplicationFallbackFontFamilies(script, [competitor])
        assert {f[0] for f in faces("한글")} == {competitor}
        unaffected = {text: faces(text) for text in ("0123456789", "中文", "あいう")}
        assert configure_korean_font_fallback()
        assert configure_korean_font_fallback()  # idempotent: no duplicate candidates
        assert QFontDatabase.applicationFallbackFontFamilies(script) == ["Malgun Gothic", competitor]
        for weight in (QFont.Weight.Normal, QFont.Weight.Bold):
            assert {f[0] for f in faces("한글", weight=weight)} == {"Malgun Gothic"}
        assert {f[0] for f in faces("한글", family=competitor)} == {competitor}
        assert {text: faces(text) for text in unaffected} == unaffected
    finally:
        QFontDatabase.setApplicationFallbackFontFamilies(script, previous)


def test_missing_korean_font_keeps_existing_fallback_policy(monkeypatch) -> None:
    monkeypatch.setattr(QFontDatabase, "families", lambda: [])
    monkeypatch.setattr(
        QFontDatabase, "setApplicationFallbackFontFamilies",
        lambda *args: pytest.fail("missing system font must not change the fallback policy"),
    )
    assert configure_korean_font_fallback() is False


def test_preview_bold_keeps_primary_and_default_fallback(qapp):
    from PyQt6.QtGui import QFont, QFontDatabase
    from strange_uta_game.frontend import font_cache
    from strange_uta_game.frontend.font_utils import DEFAULT_FONT_FAMILY
    from strange_uta_game.frontend.editor.timing.karaoke_preview import KaraokePreview

    from krok_helper.sug_compat import _patch_preview_font_families

    # 离屏平台不枚举系统字体（QFontDatabase.families() 为空），而 SUG 现在会按
    # 「字体是否已安装」解析主字体。这里显式注册 Arial 再断言回退链，测试就不
    # 依赖运行机器的字体可见性。
    arial_path = Path(r"C:\Windows\Fonts\arial.ttf")
    if not arial_path.is_file():
        pytest.skip("Arial font file required")
    font_id = QFontDatabase.addApplicationFont(str(arial_path))
    assert font_id >= 0
    font_cache.invalidate()
    _patch_preview_font_families()
    _patch_preview_font_families()
    preview = KaraokePreview()
    try:
        preview.set_font_sizes(18, main_font="Arial", ruby_font="Arial")
        expected = ["Arial", DEFAULT_FONT_FAMILY]
        assert preview._font_current.families() == expected
        assert preview._font_context.families() == expected
        assert preview._font_ruby.families() == expected
        assert preview._font_current.weight() == QFont.Weight.Bold
        assert preview._font_context.weight() == QFont.Weight.Normal
        preview.set_font_sizes(18, main_font=DEFAULT_FONT_FAMILY)
        assert preview._font_current.families() == [DEFAULT_FONT_FAMILY]
    finally:
        preview.close()
        QFontDatabase.removeApplicationFont(font_id)
        font_cache.invalidate()


@pytest.mark.parametrize("family", ["Microsoft YaHei", "Arial", "NanumBarunGothic"])
def test_lyric_bold_resolves_ascii_in_selected_family(qapp, family):
    from PyQt6.QtGui import QFont, QFontDatabase, QTextLayout
    from krok_helper.sug_compat import _patch_preview_font_families
    _patch_preview_font_families()
    from strange_uta_game.frontend.font_utils import lyrics_font

    if family not in QFontDatabase.families():
        pytest.skip("test font is not installed")
    for weight in (QFont.Weight.Normal, QFont.Weight.Bold):
        font = lyrics_font(family, 22, weight)
        assert font.styleName() in QFontDatabase.styles(family)
        layout = QTextLayout("ABCxyz0123456789", font)
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(10000)
        layout.endLayout()
        runs = line.glyphRuns()
        assert runs
        assert {run.rawFont().familyName() for run in runs} == {family}
        assert all(0 not in run.glyphIndexes() for run in runs)
        assert all(run.rawFont().weight() == weight.value for run in runs)


def test_click_focus_paints_ascii_with_primary_bold(qapp, monkeypatch):
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QFontDatabase, QPainter, QRawFont
    from PyQt6.QtTest import QTest
    from strange_uta_game.backend.domain import Project, Sentence
    from strange_uta_game.frontend.editor.timing import karaoke_preview as module

    if "Microsoft YaHei" not in QFontDatabase.families():
        pytest.skip("Microsoft YaHei required")
    from krok_helper.sug_compat import _patch_preview_font_families
    _patch_preview_font_families()
    painted = []

    class RecordingPainter(QPainter):
        def drawText(self, *args):
            if self.font().pointSize() >= 18 and args and isinstance(args[-1], str) and args[-1] in ("A", "1", "A1"):
                raw = QRawFont.fromFont(self.font())
                painted.append((raw.familyName(), raw.weight()))
            return super().drawText(*args)

    monkeypatch.setattr(module, "QPainter", RecordingPainter)
    preview = module.KaraokePreview()
    try:
        preview.resize(800, 500)
        preview.set_font_sizes(18, main_font="Microsoft YaHei")
        project = Project()
        project.add_sentence(Sentence.from_text("test", project.get_default_singer().id))
        project.add_sentence(Sentence.from_text("A1", project.get_default_singer().id))
        preview.set_project(project)
        preview.set_current_position(0, 0)
        preview.show()
        QTest.qWait(100)
        preview.grab()
        assert ("Microsoft YaHei", 400) in painted
        rect = next(rect for rect, line, char in preview._char_hitboxes if line == 1 and char == 0)
        painted.clear()
        QTest.mouseClick(preview, Qt.MouseButton.LeftButton, pos=rect.center())
        QTest.qWait(450)
        preview.grab()
        assert preview._focus_line_idx == 1
        assert ("Microsoft YaHei", 700) in painted
        assert all(family == "Microsoft YaHei" for family, _ in painted)
    finally:
        preview.close()


def test_pinned_lyric_style_keeps_chinese_and_korean_fallback(qapp):
    from krok_helper.sug_compat import _patch_preview_font_families
    _patch_preview_font_families()
    from strange_uta_game.frontend.font_utils import lyrics_font
    if sys.platform != "win32" or not all(f in QFontDatabase.families() for f in ("Arial", "Microsoft YaHei", "Malgun Gothic")):
        pytest.skip("Windows system fonts required")
    script = QChar.Script.Script_Hangul
    previous = QFontDatabase.applicationFallbackFontFamilies(script)
    try:
        configure_korean_font_fallback()
        for weight in (QFont.Weight.Normal, QFont.Weight.Bold):
            layout = QTextLayout("A1中文한글", lyrics_font("Arial", 22, weight))
            layout.beginLayout()
            line = layout.createLine()
            line.setLineWidth(10000)
            layout.endLayout()
            assert {run.rawFont().familyName() for run in line.glyphRuns()} == {"Arial", "Microsoft YaHei", "Malgun Gothic"}
    finally:
        QFontDatabase.setApplicationFallbackFontFamilies(script, previous)
