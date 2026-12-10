"""验证动画卡的分组、工程回填和条件参数使用同一份样式值。"""

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QStyle, QStyleOptionButton

from krok_helper.subtitle_render.domain.models import Style, style_from_dict, style_to_dict
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel


@pytest.fixture
def panel(qtbot):
    """让 Qt 实际排布特效卡，再验证可见控件与鼠标点击。"""
    widget = PropertyPanel()
    qtbot.addWidget(widget)
    widget.resize(960, 760)
    widget.set_style(Style())
    widget.setCurrentIndex(3)
    widget.show()
    qtbot.waitUntil(widget._entry_anim_combo.isVisible)
    return widget


def click_disclosure(panel, disclosure):
    """先滚到行，再从面板坐标点击，避免直接激活被其他控件盖住的入口。"""
    btn = disclosure.button
    panel.widget(3).ensureWidgetVisible(btn, 0, 28)
    QTest.qWait(30)
    center = btn.mapTo(panel, btn.rect().center())
    hit = panel.childAt(center)
    assert hit is btn or (hit is not None and btn.isAncestorOf(hit))
    QTest.mouseClick(hit, Qt.MouseButton.LeftButton, pos=hit.mapFrom(panel, center))


def test_default_card_disclosures_preserve_project_style(panel):
    card = panel._animation_card
    snapshot = style_to_dict(panel.subtitle_style)
    writes = QSignalSpy(panel.styleChanged)
    for control in (panel._entry_anim_combo, panel._entry_lead_spin, panel._exit_anim_combo,
                    panel._exit_fade_spin, panel._karaoke_anim_combo, panel._reverse_karaoke_anim_combo,
                    panel._stroke_flash_check, panel._fx_sing_combo):
        assert control.isVisible()
    for control in (panel._section_head_anim_combo, panel._zoom_pulse_peak_control):
        assert not control.isVisible()
    assert "跟随" in card.section_edges.summary.text()

    click_disclosure(panel, card.section_edges)
    assert panel._section_edge_check.isVisible() and not panel._section_edge_check.isChecked()
    click_disclosure(panel, card.section_edges)
    click_disclosure(panel, card.sing_details)
    assert not card.sing_details.body.isVisible()
    click_disclosure(panel, card.sing_details)
    assert panel._reverse_karaoke_anim_combo.isVisible()
    assert panel._fx_sing_combo.isVisible()
    # 全局唱字未使用放大时，逐行覆盖仍能从细节里访问同一个共用参数。
    click_disclosure(panel, card.shared_zoom)
    assert panel._zoom_pulse_peak_control.isVisible()
    click_disclosure(panel, card.sing_details)
    assert not panel._zoom_pulse_peak_control.isVisible()
    assert style_to_dict(panel.subtitle_style) == snapshot
    assert len(writes) == 0


def test_open_card_summaries_follow_language_at_narrow_width(panel, monkeypatch, qtbot):
    from PyQt6.QtCore import QTranslator
    from krok_helper import localization
    from krok_helper.subtitle_render.frontend.properties.property_panel import retranslate_properties
    from krok_helper.subtitle_render.frontend.properties.text import t

    panel.resize(320, 760)
    panel.set_style(Style(section_edge_anim_enabled=True, karaoke_stroke_flash=True, stroke_flash_gradient=True,
                          stroke_flash_strength_pct=70, wipe_feather_px=8))
    card = panel._animation_card
    snapshot = style_to_dict(panel.subtitle_style)
    writes = QSignalSpy(panel.styleChanged)
    for code, flash, feather in (("en_US", "Flash 70%", "Feather 8 px"),
                                 ("ja_JP", "閃光 70%", "ぼかし 8 px"),
                                 ("zh_CN", "闪光 70%", "羽化 8 px")):
        translator = None
        if code != "zh_CN":
            translator = QTranslator()
            assert translator.load(str(localization._CATALOG_DIR / f"workbench.{code}.qm"))
        monkeypatch.setattr(localization, "_catalog", translator)
        retranslate_properties(panel)
        qtbot.waitUntil(card.sing_details.body.isVisible)
        assert not card.section_edges.body.isVisible()
        summary = card.sing_details.summary.text()
        assert flash in summary and feather in summary
        assert panel._stroke_flash_color_btn.accessibleName() == t("闪光颜色")
        assert panel._stroke_flash_gradient.text() == t("渐变过渡")
        assert panel._stroke_flash_gradient.isChecked()
        assert card.sing_details.button.toolTip() == card.sing_details.button.accessibleDescription() == summary
        assert card.sing_details.button.accessibleName() == t("唱字细节")
        assert panel._section_tail_anim_combo.currentText() in card.section_edges.summary.text()
        viewport = panel.widget(3).viewport()
        button = card.sing_details.button
        assert button.mapTo(viewport, QPoint(button.width() - 1, 0)).x() < viewport.width()
    assert style_to_dict(panel.subtitle_style) == snapshot
    assert len(writes) == 0


def test_existing_project_summaries_and_reverse_only_zoom(panel):
    card = panel._animation_card
    # 模拟原工程文件。全局退场淡出，只有段尾用风化；也只有反向唱字使用放大。
    saved = style_from_dict({
        "entry_anim": "slide_in", "entry_lead_ms": 250, "exit_anim": "fade",
        "section_edge_anim_enabled": True, "section_head_anim": "rise",
        "section_tail_anim": "wind_dissolve", "wind_exit_direction": "up",
        "karaoke_anim": "utopia", "reverse_karaoke_anim": "zoom_pulse",
        "zoom_pulse_peak_pct": 161, "karaoke_stroke_flash": True,
        "stroke_flash_strength_pct": 70, "sing_fx": "note", "wipe_feather_px": 8,
    })
    writes = QSignalSpy(panel.styleChanged)
    panel.set_style(saved)
    assert not card.section_edges.body.isVisible() and card.sing_details.body.isVisible()
    assert "风化" in card.section_edges.summary.text()
    detail = card.sing_details.summary.text()
    for hint in ("放大", "70", "音符", "羽化"):
        assert hint in detail

    click_disclosure(panel, card.section_edges)
    assert panel._section_tail_anim_combo.currentData() == "wind_dissolve"
    assert panel._wind_direction_combo.isVisible() and panel._wind_direction_combo.currentData() == "up"
    click_disclosure(panel, card.section_edges)
    assert panel._zoom_pulse_peak_control.isVisible() and panel._zoom_pulse_peak_control.value() == 161
    assert panel._stroke_flash_check.isChecked() and panel._stroke_flash_strength.value() == 70
    assert panel._fx_sing_combo.currentData() == "note"
    assert panel._wipe_feather_control.value() == 8
    assert len(writes) == 0

    # 改成正向放大后，关闭细节仍能就近调整；此前的反向选择和倍率应继续生效。
    panel._stroke_flash_strength.setValue(58)
    panel._karaoke_anim_combo.setCurrentIndex(panel._karaoke_anim_combo.findData("zoom_pulse"))
    click_disclosure(panel, card.sing_details)
    assert "58" in card.sing_details.summary.text() and "70" not in card.sing_details.summary.text()
    assert panel._zoom_pulse_peak_control.isVisible()
    panel._zoom_pulse_peak_control.setValue(178)
    assert panel.subtitle_style.zoom_pulse_peak_pct == 178
    assert panel.subtitle_style.reverse_karaoke_anim == "zoom_pulse"

    panel.set_style(Style())
    assert not panel._zoom_pulse_peak_control.isVisible()
    assert "风化" not in card.section_edges.summary.text() and "音符" not in card.sing_details.summary.text()


@pytest.mark.parametrize("width, stacked", [(920, False), (380, True), (320, True)])
def test_animation_and_duration_reflow_together(qtbot, panel, width, stacked):
    """宽度变化只在两对控件之间换行，时长始终紧跟对应的动画选择。"""
    panel.resize(width, 760)
    page = panel.widget(3)
    viewport = page.viewport()
    entry, entry_ms = panel._entry_anim_combo, panel._entry_lead_spin
    exit_, exit_ms = panel._exit_anim_combo, panel._exit_fade_spin

    def center(control):
        return control.mapTo(viewport, control.rect().center())

    qtbot.waitUntil(lambda: (center(exit_).y() > center(entry).y() + 8) == stacked)
    for effect, duration in ((entry, entry_ms), (exit_, exit_ms)):
        assert abs(center(effect).y() - center(duration).y()) <= 2
        assert center(effect).x() < center(duration).x()
        assert viewport.rect().contains(duration.mapTo(viewport, QPoint(duration.width() - 1, duration.height() // 2)))
    assert center(panel._karaoke_anim_combo).y() > center(exit_).y()

    if stacked:
        # 别的卡可能撑宽整页；展开的细节也要放在滚区实际可见的宽度里。
        panel.set_style(Style(section_edge_anim_enabled=True, section_tail_anim="wind_dissolve",
                              reverse_karaoke_anim="zoom_pulse", karaoke_stroke_flash=True))
        click_disclosure(panel, panel._animation_card.section_edges)
        for field in (panel._section_head_anim_combo, panel._section_tail_anim_combo, panel._wind_direction_combo,
                      panel._reverse_karaoke_anim_combo, panel._zoom_pulse_peak_control, panel._stroke_flash_strength,
                      panel._fx_sing_combo, panel._wipe_feather_control):
            assert field.isVisible()
            assert 0 <= field.mapTo(viewport, QPoint()).x()
            assert field.mapTo(viewport, QPoint(field.width() - 1, 0)).x() < viewport.width()


@pytest.mark.parametrize("width, wide", [(850, True), (320, False)])
def test_sing_detail_control_layout_and_particle_variant(qtbot, panel, width, wide):
    """用「星光闪烁 · 上飘」的旧配置验证展开后的排列，以及真实的编辑值。"""
    panel.resize(width, 760)
    panel.set_style(Style(sing_fx="twinkle", karaoke_stroke_flash=False))
    details = panel._animation_card.sing_details
    viewport = panel.widget(3).viewport()
    reverse = panel._reverse_karaoke_anim_combo
    particle = panel._fx_sing_combo
    variant = particle.variant_field.combo
    flash = panel._stroke_flash_check
    strength = panel._stroke_flash_strength
    feather = panel._wipe_feather_control

    def bounds(widget):
        return QRect(widget.mapTo(viewport, QPoint()), widget.size())

    def check_particle_labels():
        # Fluent 下拉框按按钮的内容区绘字；只核对外框位置会漏掉「只剩箭头」的回归。
        for combo in (particle, variant):
            option = QStyleOptionButton()
            combo.initStyleOption(option)
            text_rect = combo.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, combo)
            assert text_rect.width() >= combo.fontMetrics().horizontalAdvance(combo.currentText()), combo.currentText()

    assert variant.isVisible() and variant.currentData() == "twinkle"
    color = panel._stroke_flash_color_btn
    gradient = panel._stroke_flash_gradient
    assert not gradient.isVisible() and not gradient.isChecked()
    assert not strength.isVisible() and not color.isVisible()
    assert color.color == "#FFFFFF"

    def check_layout():
        if wide:
            # 两个同级选择框共用输入基线；闪光和羽化分别归入下一排的左右栏。
            assert abs(bounds(reverse).top() - bounds(particle).top()) <= 2
            assert bounds(reverse).right() < bounds(particle).left()
            assert bounds(flash).top() > bounds(variant).bottom()
            assert bounds(flash).right() < bounds(feather).left()
        else:
            assert bounds(reverse).bottom() < bounds(particle).top()
            assert bounds(variant).bottom() < bounds(flash).top() < bounds(feather).top()

    qtbot.waitUntil(check_layout)
    qtbot.waitUntil(check_particle_labels)

    variant.setCurrentIndex(variant.findData("twinkle_classic"))
    assert panel.subtitle_style.sing_fx == "twinkle_classic"
    assert variant.currentText() == "原地闪烁（旧版）"
    qtbot.waitUntil(check_particle_labels)
    flash.click()
    qtbot.waitUntil(strength.isVisible)
    assert color.isVisible()
    assert gradient.isVisible()
    gradient.click()
    color.colorEntered.emit("#5074FA")
    assert color.color == "#5074FA"
    saved = style_from_dict(style_to_dict(panel.subtitle_style))
    assert saved.stroke_flash_color == "#5074FA"
    assert saved.stroke_flash_gradient
    strength.setValue(68)
    assert panel.subtitle_style.karaoke_stroke_flash
    assert panel.subtitle_style.stroke_flash_strength_pct == 68

    def check_strength_layout():
        for control in (reverse, particle, variant, flash, strength, color, feather):
            assert 0 <= bounds(control).left() and bounds(control).right() < viewport.width()
        if wide:
            assert bounds(strength).right() < bounds(feather).left()
        else:
            assert bounds(strength).bottom() < bounds(feather).top()

    qtbot.waitUntil(check_strength_layout)

    # 收起与再展开只切换界面，已选择的旧版变体和闪光强度应完整保留。
    writes = QSignalSpy(panel.styleChanged)
    click_disclosure(panel, details)
    assert "原地闪烁" in details.summary.text() and "68%" in details.summary.text()
    click_disclosure(panel, details)
    assert len(writes) == 0
    assert variant.currentData() == "twinkle_classic" and strength.value() == 68
