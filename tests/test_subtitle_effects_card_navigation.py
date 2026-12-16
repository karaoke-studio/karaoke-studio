"""用真实 Qt 点击验证特效页悬浮标签的布局、定位和工程状态。"""

from copy import deepcopy

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QAbstractButton, QToolButton, QWidget
from qfluentwidgets import PushButton

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.frontend.properties.controls.widgets import CollapsibleSection, SubGroup
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from post_filter_fixture import filter_style


CARD_TITLES = ("入退场/唱字动画", "扫字线", "粒子设置", "画面后期", "音量柱", "指示灯", "行背景带")


@pytest.fixture
def effects_panel(qtbot):
    """混用已开和已关的特效，并保留非默认值，以便捕获导航引起的意外写入。"""
    panel = PropertyPanel()
    qtbot.addWidget(panel)
    panel.set_style(filter_style(post_filter_enabled=False, post_filter_strength_pct=37,
                          scanline_enabled=True, entry_anim="snow_solid"))
    panel.resize(420, 780)
    panel.setCurrentIndex(3)
    panel.show()
    page = panel.widget(3)
    qtbot.waitUntil(lambda: page.verticalScrollBar().maximum() > 0)
    bar = panel.findChild(QWidget, "EffectsCardTabs")
    assert bar is not None and bar.isVisible()
    tabs = {button.accessibleName(): button for button in bar.findChildren(QToolButton)
            if button.accessibleName() in CARD_TITLES}
    cards = {}
    layout = page.widget().layout()
    for row in range(layout.count()):
        card = layout.itemAt(row).widget()
        if isinstance(card, CollapsibleSection):
            cards[card.header.text()] = card
    assert tuple(cards) == CARD_TITLES
    assert set(tabs) == set(cards)
    qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, cards[CARD_TITLES[0]]))
    return panel, page, bar, tabs, cards


def _rect_in(parent, widget):
    """将不同父控件下的矩形映射到同一个坐标系，以便检查遮挡。"""
    return QRect(parent.mapFromGlobal(widget.mapToGlobal(QPoint())), widget.size())


def _inside(page, widget):
    """确认目标控件整个处于可滚动内容的可视窗口中。"""
    viewport = page.viewport()
    return widget.isVisible() and viewport.rect().contains(_rect_in(viewport, widget))


def _can_click(panel, button):
    """确认标签中心实际能被鼠标命中，避免直接发送事件绕过横向裁剪。"""
    point = button.mapTo(panel, button.rect().center())
    hit = panel.childAt(point)
    return hit is button or (hit is not None and button.isAncestorOf(hit))


def _check_header_navigation(panel, page, bar, card):
    """开关紧贴标题，浮条靠右；标题行的三个点击区彼此独立。"""
    title = _rect_in(panel, card.header)
    floating = _rect_in(panel, bar)
    assert _inside(page, bar) and _can_click(panel, card.header)
    assert abs(floating.center().y() - title.center().y()) <= 2
    assert title.right() < floating.left()
    if card.header_switch is not None:
        switch = _rect_in(panel, card.header_switch)
        assert 4 <= switch.left() - title.right() - 1 <= 12
        assert abs(switch.center().y() - title.center().y()) <= 2
        assert switch.right() < floating.left()
        assert _can_click(panel, card.header_switch)
    if card.is_expanded():
        content = card.content_layout.parentWidget()
        assert floating.bottom() < _rect_in(panel, content).top()


def _click_tab(panel, bar, tab):
    """窄屏先点可见的左右箭头，看到目标标签后再点它。"""
    # 长标题会挤窄可一次翻过的距离，最窄状态可能需要多次翻页才能抵达末项。
    for _ in range(len(CARD_TITLES) * 3):
        if _can_click(panel, tab):
            QTest.mouseClick(tab, Qt.MouseButton.LeftButton)
            return
        to_left = tab.mapTo(bar, tab.rect().center()).x() < bar.width() // 2
        name = "EffectsCardTabsPrevious" if to_left else "EffectsCardTabsNext"
        arrow = bar.findChild(QAbstractButton, name)
        assert arrow is not None and arrow.isEnabled() and _can_click(panel, arrow)
        QTest.mouseClick(arrow, Qt.MouseButton.LeftButton)
        QTest.qWait(230)
    pytest.fail(f"横向浏览后仍无法点击 {tab.accessibleName()}")


def test_narrow_tabs_post_filter_round_trip(qtbot, effects_panel):
    """鼠标定位关闭的后期并返回，浮条始终与所选卡片的标题同行。"""
    panel, page, bar, tabs, cards = effects_panel
    post = cards["画面后期"]
    animation = cards["入退场/唱字动画"]
    panel.resize(360, 780)
    qtbot.waitUntil(lambda: page.viewport().width() <= 360)
    before = deepcopy(panel.subtitle_style)
    writes = QSignalSpy(panel.styleChanged)
    qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, animation))
    assert not post.is_expanded() and not post.header_switch.isChecked()

    _click_tab(panel, bar, tabs["画面后期"])
    qtbot.waitUntil(lambda: _inside(page, post.header) and _inside(page, panel._post_filter_kind_combo))
    assert post.is_expanded() and tabs["画面后期"].isChecked()
    qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, post))
    assert page.verticalScrollBar().value() > 0

    page.verticalScrollBar().setValue(0)
    _click_tab(panel, bar, tabs["画面后期"])
    qtbot.waitUntil(lambda: _inside(page, post.header))
    _click_tab(panel, bar, tabs["入退场/唱字动画"])
    qtbot.waitUntil(lambda: _inside(page, animation.header) and _inside(page, panel._entry_anim_combo))
    assert tabs["入退场/唱字动画"].isChecked()
    assert post.is_expanded() and not post.header_switch.isChecked()
    qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, animation))
    assert panel.subtitle_style == before and len(writes) == 0
    panel.setCurrentIndex(0)
    qtbot.waitUntil(lambda: not bar.isVisible())
    panel.setCurrentIndex(3)
    qtbot.waitUntil(bar.isVisible)


def test_wide_tabs_show_seven_cards_in_one_right_aligned_row(qtbot, effects_panel):
    """截图宽度下一次点击任一卡片；七个入口按原顺序排在同一行右侧。"""
    panel, page, bar, tabs, cards = effects_panel
    panel.resize(1080, 780)
    buttons = [tabs[title] for title in CARD_TITLES]
    qtbot.waitUntil(lambda: _rect_in(panel, bar).left() > panel.width() - _rect_in(panel, bar).right())
    qtbot.waitUntil(lambda: all(_can_click(panel, tab) for tab in buttons))
    rects = [_rect_in(panel, tab) for tab in buttons]
    assert len({rect.center().y() for rect in rects}) == 1
    assert all(left.right() < right.left() for left, right in zip(rects, rects[1:]))
    assert rects[0].left() > panel.width() - rects[-1].right()
    _check_header_navigation(panel, page, bar, cards[CARD_TITLES[0]])
    before = deepcopy(panel.subtitle_style)
    writes = QSignalSpy(panel.styleChanged)
    for card in cards.values():
        card.set_expanded(False)
    for title, card in cards.items():
        previous = {key: other.is_expanded() for key, other in cards.items() if key != title}
        QTest.mouseClick(tabs[title], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: card.is_expanded() and _inside(page, card.header))
        assert all(cards[key].is_expanded() == expanded for key, expanded in previous.items())
        assert [key for key, tab in tabs.items() if tab.isChecked()] == [title]
        qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, card))
    assert panel.subtitle_style == before and len(writes) == 0


def test_narrow_overflow_and_keyboard_reach_both_ends(qtbot, effects_panel):
    """窄屏可点箭头浏览末项，键盘也可跨越裁剪区域并看到当前项。"""
    panel, page, bar, tabs, cards = effects_panel
    panel.resize(320, 640)
    first = tabs[CARD_TITLES[0]]
    last = tabs[CARD_TITLES[-1]]
    qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, cards[CARD_TITLES[0]]))
    next_arrow = bar.findChild(QAbstractButton, "EffectsCardTabsNext")
    qtbot.waitUntil(lambda: not _can_click(panel, last) and _can_click(panel, next_arrow))
    writes = QSignalSpy(panel.styleChanged)
    _click_tab(panel, bar, last)
    qtbot.waitUntil(lambda: last.isChecked() and _inside(page, cards[CARD_TITLES[-1]].header))
    qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, cards[CARD_TITLES[-1]]))
    _click_tab(panel, bar, first)
    qtbot.waitUntil(lambda: first.isChecked() and _inside(page, cards[CARD_TITLES[0]].header))

    first.setFocus()
    QTest.keyClick(first, Qt.Key.Key_End)
    qtbot.waitUntil(lambda: last.isChecked() and _can_click(panel, last))
    QTest.keyClick(last, Qt.Key.Key_Left)
    light = tabs["指示灯"]
    qtbot.waitUntil(lambda: light.isChecked() and _inside(page, cards["指示灯"].header))
    QTest.keyClick(light, Qt.Key.Key_Home)
    qtbot.waitUntil(lambda: first.isChecked() and _can_click(panel, first))
    QTest.keyClick(first, Qt.Key.Key_Space)
    qtbot.waitUntil(lambda: _inside(page, panel._entry_anim_combo))
    assert len(writes) == 0


def test_vertical_browsing_and_wide_narrow_wide_reflow(qtbot, effects_panel):
    """纵向浏览只更新标签；窗口变窄又变宽后，七个标签的完整文字都可点击。"""
    panel, page, bar, tabs, cards = effects_panel
    before = deepcopy(panel.subtitle_style)
    writes = QSignalSpy(panel.styleChanged)
    expanded = {name: card.is_expanded() for name, card in cards.items()}
    for width in (1080, 320, 1080):
        panel.resize(width, 780)
        qtbot.waitUntil(lambda: panel.width() == width and page.verticalScrollBar().maximum() > 0)
        QTest.qWait(50)
        # 长卡的参数继续向上滚动时，标题和导航留在正文视口上沿，仍可切换卡片。
        animation = cards[CARD_TITLES[0]]
        scroll_bar = page.verticalScrollBar()
        middle = animation.header.height() * 3
        assert middle < animation.height() and middle < scroll_bar.maximum()
        scroll_bar.setValue(middle)
        qtbot.waitUntil(lambda: _can_click(panel, animation.header) and _can_click(panel, tabs[CARD_TITLES[0]]))
        floating = _rect_in(panel, bar)
        assert abs(floating.center().y() - _rect_in(panel, animation.header).center().y()) <= 2
        assert 0 <= _rect_in(panel, page.viewport()).top() - floating.bottom() <= animation.header.height()
        assert scroll_bar.value() == middle
        # 用户自己浏览到底部和顶部，导航应跟随，不能自动展开或启用路过的卡片。
        pages = scroll_bar.maximum() // scroll_bar.pageStep() + 1
        for _ in range(pages):
            QTest.keyClick(page, Qt.Key.Key_PageDown)
        qtbot.waitUntil(lambda: tabs["行背景带"].isChecked() and _can_click(panel, tabs["行背景带"]))
        for _ in range(pages):
            QTest.keyClick(page, Qt.Key.Key_PageUp)
        qtbot.waitUntil(lambda: tabs["入退场/唱字动画"].isChecked() and _can_click(panel, tabs["入退场/唱字动画"]))
        if width == 1080:
            # 检查两侧文字边缘实际能被鼠标命中，仅校验中心可能漏掉首尾裁字。
            for tab in tabs.values():
                assert tab.width() >= tab.sizeHint().width()
                half_text = tab.fontMetrics().horizontalAdvance(tab.text()) // 2
                for dx in (-half_text, half_text):
                    point = tab.rect().center() + QPoint(dx, 0)
                    assert panel.childAt(tab.mapTo(panel, point)) is tab
    assert {name: card.is_expanded() for name, card in cards.items()} == expanded
    assert panel.subtitle_style == before and len(writes) == 0


def test_effects_header_tracks_theme_while_docked(qapp, effects_panel):
    """标题吸顶、原地切换主题和滚回卡片时，背景与文字都应跟随当前主题。"""
    from krok_helper.theme_workbench import ThemeMode, theme

    _, page, _, _, cards = effects_panel
    card = cards[CARD_TITLES[0]]
    row = card.header.parentWidget()
    scroll = page.verticalScrollBar()
    original = theme.mode
    try:
        for mode, docked in (
            (ThemeMode.DARK, False), (ThemeMode.DARK, True),
            (ThemeMode.LIGHT, True), (ThemeMode.DARK, True), (ThemeMode.DARK, False),
        ):
            theme.mode = mode
            scroll.setValue(3 * row.height() if docked else 0)
            qapp.processEvents()
            assert (row.parentWidget() is not card) == docked
            # 标题左侧的内边距只绘制背景，避开箭头和文字。
            image = row.grab().toImage()
            dark = mode == ThemeMode.DARK
            assert (image.pixelColor(3, image.height() // 2).lightness() < 128) == dark
            assert (card.header.palette().buttonText().color().lightness() > 128) == dark
    finally:
        theme.mode = original


def test_docking_keeps_preview_action_and_other_pages_accessible(qtbot, effects_panel):
    """宽窄面板都从主导航下方直接显示卡片，预览按钮与其他属性页可正常访问。"""
    panel, page, bar, tabs, cards = effects_panel
    # 已显示的面板动态挂入动作后，预览按钮也必须有自己的点击位置。
    preview = PushButton("预览窗口", panel)
    panel.set_navigation_action(preview)
    qtbot.waitUntil(preview.isVisible)
    preview_clicks = QSignalSpy(preview.clicked)
    effects = panel._navigation.widget("effects")
    timing = panel._navigation.widget("timing")
    for width in (1500, 420, 1500):
        panel.resize(width, 780)
        qtbot.waitUntil(lambda: panel.width() == width)
        qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, cards[CARD_TITLES[0]]))
        if width == 1500:
            qtbot.waitUntil(lambda: all(_can_click(panel, tab) for tab in tabs.values()))
        assert _can_click(panel, preview)
        QTest.mouseClick(preview, Qt.MouseButton.LeftButton)
        # 其他页没有卡片导航；比较同宽时的视口顶部可直接捕获额外占用的一整行。
        effects_top = _rect_in(panel, page.viewport()).top()
        panel.setCurrentIndex(2)
        qtbot.waitUntil(lambda: not bar.isVisible())
        assert abs(effects_top - _rect_in(panel, panel.widget(2).viewport()).top()) <= 2
        panel.setCurrentIndex(3)
        qtbot.waitUntil(bar.isVisible)
    assert len(preview_clicks) == 3
    QTest.mouseClick(timing, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: panel.currentIndex() == 2 and not bar.isVisible())
    assert _can_click(panel, timing) and _can_click(panel, effects) and _can_click(panel, preview)
    QTest.mouseClick(preview, Qt.MouseButton.LeftButton)
    assert len(preview_clicks) == 4
    QTest.mouseClick(effects, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: panel.currentIndex() == 3 and bar.isVisible())
    qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, cards[CARD_TITLES[0]]))


@pytest.mark.parametrize("width", [420, 1000])
def test_short_cards_at_bottom_keep_their_own_header_controls(qtbot, effects_panel, width):
    """多张卡同时容纳于视口、不能靠滚动把选中卡推至顶部时，也对齐所选标题。"""
    panel, page, bar, tabs, cards = effects_panel
    panel.resize(width, 740)
    for card in cards.values():
        card.set_expanded(False)
    light = cards["指示灯"]
    # 折起卡内参数组，真实构造页尾数张卡同屏的情形，不依赖显示器容纳超高窗口。
    for group in light.findChildren(SubGroup):
        group.set_collapsed(True)
    _click_tab(panel, bar, tabs["指示灯"])
    qtbot.waitUntil(lambda: light.is_expanded() and tabs["指示灯"].isChecked())
    qtbot.waitUntil(lambda: _check_header_navigation(panel, page, bar, light))
    assert _rect_in(panel, light.header).top() > _rect_in(panel, page.viewport()).top() + light.header.height()
    # 在公共面板的真实坐标上点开关和标题，确保浮条没有拦截这两个点击目标。
    switch = light.header_switch
    checked = switch.isChecked()
    target = panel.childAt(switch.mapTo(panel, switch.rect().center()))
    QTest.mouseClick(target, Qt.MouseButton.LeftButton)
    assert switch.isChecked() != checked and light.is_expanded()
    assert panel.subtitle_style.lit_enabled == switch.isChecked()
    # 点标题应只改变卡片的展开状态，刚才启用的效果和参数均需保留。
    style_after_toggle = deepcopy(panel.subtitle_style)
    title_target = panel.childAt(light.header.mapTo(panel, light.header.rect().center()))
    QTest.mouseClick(title_target, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not light.is_expanded())
    assert switch.isChecked() != checked and panel.subtitle_style == style_after_toggle
