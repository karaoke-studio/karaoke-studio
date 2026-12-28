"""回归合并后的动画选择：操作界面始终读写旧项目的具体效果 ID。"""
import pytest
from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from krok_helper.subtitle_render.domain.effect_catalog import (
    ENTRY_ANIMATION_GROUPS, EXIT_ANIMATION_GROUPS, effect_family, effect_label, effect_options,
)
from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import make_effect_preview_combo
from krok_helper.subtitle_render.frontend.properties.controls.effect_variants import make_variant_field
from krok_helper.subtitle_render.frontend.properties.controls.grouped_animation_combo import GroupedAnimationComboBox


@pytest.mark.parametrize(("scope", "old_id", "expected", "family_name"), (
    ("entry", "snow_solid", "雪花（实心）", "飘舞"),
    ("exit", "rise", "向上移动", "整行移动"),
    ("sing_fx", "twinkle_classic", "原地闪烁（旧版）", "星光闪烁"),
    ("scanline_effect", "snow_solid", "实心", "雪花"),
))
def test_read_old_style_reselect_family_and_edit_with_keyboard(qapp, scope, old_id, expected, family_name):
    """屏蔽模型信号回填旧档后，主项、具体样式和悬停样片都应指向原来的变体。"""
    panel = QWidget()
    layout = QVBoxLayout(panel)
    if scope in ("entry", "exit"):
        groups = ENTRY_ANIMATION_GROUPS if scope == "entry" else EXIT_ANIMATION_GROUPS
        main = GroupedAnimationComboBox(groups, panel)
    else:
        main = make_effect_preview_combo(scope, panel)
    for text, key in effect_options(scope):
        main.addItem(text, key)
    field = make_variant_field(main, scope)
    layout.addWidget(main)
    layout.addWidget(field)
    panel.show()
    try:
        writes = []
        main.currentIndexChanged.connect(lambda _: writes.append(main.currentData()))
        with QSignalBlocker(main):
            main.setCurrentIndex(main.findData(old_id))
        assert not writes
        assert main.currentText() == effect_label(scope, old_id)
        assert field.combo.currentText() == expected
        assert field.isVisible()

        # 主菜单只显示一个同族入口，其默认动作与样片都保留当前的具体样式。
        if scope in ("entry", "exit"):
            menu = main.build_grouped_menu()
            names = menu.visible_option_texts()
            preview_keys = [menu.row_animation_key(i) for i in range(menu.view.count())]
        else:
            menu = main.build_preview_menu()
            names = [menu.view.item(i).text() for i in range(menu.view.count())]
            preview_keys = [menu.row_item_data(i) for i in range(menu.view.count())]
        expected_names = {family.title if (family := effect_family(scope, key)) else label
                          for label, key in effect_options(scope)}
        assert sorted(names) == sorted(expected_names)
        assert names.count(family_name) == 1
        assert old_id in preview_keys
        menu.action_for_combo_index(main.currentIndex()).trigger()
        assert main.currentData() == old_id and writes == []
        menu.close()

        variant_menu = field.combo.build_preview_menu()
        assert variant_menu.row_item_data(field.combo.currentIndex()) == old_id
        variant_menu.close()
        QTest.keyClick(field.combo, Qt.Key.Key_Home)
        assert writes == [field.combo.itemData(0)]
        assert main.currentData() == field.combo.currentData()
        main.setDisabled(True)
        assert not field.isEnabled()
        main.setEnabled(True)
        assert field.isEnabled()
        with QSignalBlocker(main):
            main.setCurrentIndex(main.findData("none"))
        assert field.isHidden()
    finally:
        panel.close()
        panel.deleteLater()
