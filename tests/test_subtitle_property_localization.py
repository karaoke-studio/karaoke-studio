from PyQt6.QtCore import QEvent, QPoint, QTranslator, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QTest

from krok_helper import localization
from krok_helper.subtitle_render.domain.models import Style, TitleOverlay
from krok_helper.subtitle_render.frontend.properties.color_controls import _ColorDialog
from krok_helper.subtitle_render.frontend.properties.controls.timing_help import TimingHelpButton
from krok_helper.subtitle_render.frontend.properties.pages.registry import PROPERTY_PAGE_DEFINITIONS
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.frontend.properties.text import retranslate_properties, t


def _use_catalog(monkeypatch, language):
    translator = None
    if language != "zh_CN":
        translator = QTranslator()
        assert translator.load(str(localization._CATALOG_DIR / f"workbench.{language}.qm"))
    monkeypatch.setattr(localization, "_catalog", translator)


def test_role_sample_window_keeps_geometry_custom_name_and_render_on_language_change(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.properties.controls.font_preview import _FontPreviewWidget

    _use_catalog(monkeypatch, "zh_CN")
    preview = _FontPreviewWidget(None, compact=True)
    preview.show()
    role = "布局 <b>歌手</b> " + "長い名前" * 8
    preview.set_preview_state(Style(), "custom:" + role, "latin")
    QTest.keyClick(preview.canvas, Qt.Key.Key_Space)
    window = preview._sample_window
    try:
        window.resize(290, 230)
        window.move(60, 75)
        qapp.processEvents()
        geometry = window.frameGeometry()
        generation = window.canvas._render_generation
        for language in ("en_US", "ja_JP", "zh_CN"):
            _use_catalog(monkeypatch, language)
            retranslate_properties(preview)
            qapp.processEvents()
            assert window is preview._sample_window and window.isVisible()
            title = t("样式预览 · {name}", name=role)
            assert window.windowTitle() == window.titleBar.titleLabel.toolTip() == title
            assert window.titleBar.titleLabel.textFormat() == Qt.TextFormat.PlainText
            assert preview.target_caption.text() == t("编辑对象：{name}", name=role)
            assert window.titleBar.closeBtn.accessibleName() == t("关闭样字预览")
            assert preview.canvas.accessibleDescription() == t("点击打开独立预览")
            assert window.frameGeometry() == geometry
            assert window.titleBar.closeBtn.geometry().right() == window.titleBar.rect().right()
            assert window.canvas._render_generation == generation
            assert (preview._sample_text, preview._ruby_text) == ("LinK", "リンク")
        preview.set_sample_window_context_allowed(False)
        _use_catalog(monkeypatch, "ja_JP")
        retranslate_properties(preview)
        assert not window.isVisible()
        assert window.windowTitle() == t("样式预览 · {name}", name=role)
        preview.set_sample_window_context_allowed(True)
        assert window.isVisible() and window.frameGeometry() == geometry
        preview.set_preview_state(Style(), "global", "japanese")
        _use_catalog(monkeypatch, "en_US")
        retranslate_properties(preview)
        assert window.windowTitle() == "Style preview · Global default"
        assert (preview._sample_text, preview._ruby_text) == ("人", "ひと")
    finally:
        window.close()
        preview.close()


def test_property_language_switch_keeps_role_title_and_navigation(qapp, monkeypatch):
    _use_catalog(monkeypatch, "zh_CN")
    panel = PropertyPanel()
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    panel.resize(320, 760)
    panel.show()
    panel.set_style(Style(title_overlays=[TitleOverlay(name="布局", text_template="标题 {artist}")]))
    panel.merge_roles(["布局"])
    panel.set_current_scheme_key("custom:布局")
    style = panel.subtitle_style
    card = panel._title_cards[0]
    edits = []
    panel.styleChanged.connect(edits.append)
    for language in ("en_US", "ja_JP", "zh_CN"):
        _use_catalog(monkeypatch, language)
        retranslate_properties(panel)
        qapp.processEvents()
        assert panel.subtitle_style is style
        assert panel.current_scheme_key() == "custom:布局"
        assert panel._singer_combo.currentText() == "布局"
        assert panel._singer_combo.itemText(0) == t("全局默认")
        assert card.section.header.text() == card.name_edit.text() == "布局"
        assert card.text_edit.toPlainText() == "标题 {artist}"
        for index, page in enumerate(PROPERTY_PAGE_DEFINITIONS):
            tab = panel._navigation.widget(page.route_key)
            assert tab.text() == tab.accessibleName() == t(page.label)
            assert tab.width() >= tab.sizeHint().width()
            tab.click()
            assert panel.currentIndex() == index
        panel.setCurrentIndex(0)
        qapp.processEvents()
        for width in (320, 620):
            panel.resize(width, 760)
            qapp.processEvents()
            for index in range(panel._role_navigation_layout.count()):
                button = panel._role_navigation_layout.itemAt(index).widget()
                assert button.isVisible()
                left = button.mapTo(panel, QPoint()).x()
                assert 0 <= left < left + button.width() <= panel.width()
                assert panel._role_navigation.rect().contains(button.geometry())
    assert edits == []
    panel.close()


def test_property_popover_and_prewarmed_color_dialog_retranslate(qapp, monkeypatch):
    _use_catalog(monkeypatch, "en_US")
    panel = PropertyPanel()
    button = panel.findChildren(TimingHelpButton)[0]
    popover = button._ensure_popover()
    english = popover._summary_label.text()
    assert english != popover._spec.summary
    color = _ColorDialog(QColor("#445566"))
    english_title = color.windowTitle()
    _use_catalog(monkeypatch, "ja_JP")
    retranslate_properties(panel)
    qapp.sendEvent(popover, QEvent(QEvent.Type.LanguageChange))
    qapp.sendEvent(color, QEvent(QEvent.Type.LanguageChange))
    assert popover._summary_label.text() == t(popover._spec.summary)
    assert popover._summary_label.text() != english
    assert color.windowTitle() == t("选择颜色") != english_title
    assert color.currentColor().name() == "#445566"
    color.close()
    panel.close()


def test_open_preset_libraries_keep_filtered_checked_rows(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.models import LyricsLayout, SubtitleStyleScheme
    from krok_helper.subtitle_render.frontend.properties.layout_library_dialog import LayoutLibraryDialog
    from krok_helper.subtitle_render.frontend.properties.preset_manager import StylePreset, StylePresetManagerDialog
    from krok_helper.subtitle_render.settings.layout_presets import LayoutPreset

    _use_catalog(monkeypatch, "zh_CN")
    preset = StylePreset(name="时间", preset_id="my-style")
    styles = StylePresetManagerDialog({"my-style": preset}, SubtitleStyleScheme(), "布局")
    layouts = LayoutLibraryDialog([LayoutPreset(LyricsLayout(name="时间", layout_id="my-layout"))])
    rows = [styles._preset_list.item(0), layouts._list.item(0)]
    for dialog, row in zip((styles, layouts), rows):
        dialog._filter_edit.setText("时间")
        row.setCheckState(Qt.CheckState.Checked)
    original = [rows[0].text(), rows[1].toolTip()]
    _use_catalog(monkeypatch, "en_US")
    for dialog, row in zip((styles, layouts), rows):
        qapp.sendEvent(dialog, QEvent(QEvent.Type.LanguageChange))
        assert dialog._filter_edit.text() == "时间"
        assert row.checkState() == Qt.CheckState.Checked
    assert styles._preset_list.item(0) is rows[0] and layouts._list.item(0) is rows[1]
    for current, previous in zip((rows[0].text(), rows[1].toolTip()), original):
        assert "时间" in current and current != previous
    styles.close()
    layouts.close()
