"""验证在属性面板选择布丁回弹后，预览收到的样式和重开的工程保留同一个 ID。"""

import pytest

from krok_helper.subtitle_render.domain.effect_catalog import effect_options
from krok_helper.subtitle_render.domain.models import Style, style_from_dict, style_to_dict
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.project.store import load_render_project, save_render_project
from krok_helper.subtitle_render.settings.property_controllers import normalize_entry_animation, normalize_exit_animation


@pytest.mark.parametrize(
    ("scope", "normalize", "opposite_id"),
    [("entry", normalize_entry_animation, "slide_out"), ("exit", normalize_exit_animation, "slide_in")],
)
def test_animation_controller_accepts_each_menu_id(scope, normalize, opposite_id):
    """逐项核对主项和折叠变体都能写回；跨方向和未知值仍回落到无动画。"""
    for _, effect_id in effect_options(scope):
        assert normalize(effect_id) == effect_id
    for invalid in (opposite_id, "unknown", None):
        assert normalize(invalid) == "none"


def _choose(combo, effect_id):
    """选中实际控件中的目录项，让 currentIndexChanged 走面板的样式写回路径。"""
    index = combo.findData(effect_id)
    assert index >= 0
    combo.setCurrentIndex(index)


@pytest.mark.parametrize(
    ("field", "opposite", "section_field", "other_section"),
    [
        ("entry_anim", "exit_anim", "section_head_anim", "section_tail_anim"),
        ("exit_anim", "entry_anim", "section_tail_anim", "section_head_anim"),
    ],
)
def test_pudding_selected_from_properties_reaches_preview_and_saved_project(
    qapp, tmp_path, field, opposite, section_field, other_section
):
    """分开操作两端；检查发送给预览的样式、磁盘数据以及面板重新加载后的显示值。"""
    panel = PropertyPanel()
    changes = []
    panel.styleChanged.connect(changes.append)
    effect_id = "pudding_bounce"
    try:
        initial = Style(entry_anim="fade", exit_anim="fade",
                        section_head_anim="fade", section_tail_anim="fade")
        panel.set_style(initial)
        chosen = getattr(panel, f"_{field}_combo")
        section = getattr(panel, f"_{section_field}_combo")
        _choose(chosen, effect_id)

        assert getattr(panel.subtitle_style, field) == getattr(changes[-1], field) == effect_id
        assert getattr(changes[-1], opposite) == "fade"
        assert getattr(changes[-1], section_field) == "fade"

        panel._section_edge_check.setChecked(True)
        _choose(section, effect_id)
        expected = {field: effect_id, opposite: "fade", section_field: effect_id, other_section: "fade"}
        assert {name: getattr(changes[-1], name) for name in expected} == expected

        path = tmp_path / "布丁回弹.yurika"
        save_render_project(path, {"style": style_to_dict(panel.subtitle_style)})
        saved = load_render_project(path)["style"]
        assert {name: saved[name] for name in expected} == expected
        # 先切走再重新装入，排除控件还显示上次选择造成的假阳性。
        panel.set_style(initial)
        panel.set_style(style_from_dict(saved))
        assert panel._section_edge_check.isChecked()
        for name, effect in expected.items():
            assert getattr(panel, f"_{name}_combo").currentData() == effect
    finally:
        panel.close()
        panel.deleteLater()
