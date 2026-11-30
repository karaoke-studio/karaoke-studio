"""四种独立退场的菜单、工程读写和 QPainter 样片回归。"""
from dataclasses import replace

import numpy as np
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QImage, QPainter

from krok_helper.subtitle_render.domain.models import Style, style_from_dict, style_to_dict, style_with_line_animation
from krok_helper.subtitle_render.domain.timing import LineAnimationOverride, TimingLine, VISUAL_EXIT_LABELS
from krok_helper.subtitle_render.engine.render.effects.visual_exit import exit_progress, paint_visual_exit_layer
from krok_helper.subtitle_render.frontend.editor.lyrics_list import _LineAnimationDialog
from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import AnimationPreviewCanvas
from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel
from krok_helper.subtitle_render.serialization.timing import line_animation_override_from_dict, line_animation_override_to_dict


def test_visual_exits_are_independent_and_wind_direction_restores(qapp):
    """从菜单换挡再重新载入，所有退场均有自己的稳定 ID，风向只在需要时显示。"""
    panel = PropertyPanel()
    try:
        kinds = panel._exit_anim_combo
        panel.set_style(Style(exit_anim="wind_dissolve", wind_exit_direction="left"))
        assert not panel._wind_direction_field.isHidden()
        assert panel._wind_direction_combo.currentData() == "left"
        for kind, label in VISUAL_EXIT_LABELS.items():
            assert kinds.itemText(kinds.findData(kind)) == label
            assert panel._entry_anim_combo.findData(kind) == -1
            kinds.setCurrentIndex(kinds.findData(kind))
            saved = style_to_dict(panel.subtitle_style)
            assert style_from_dict(saved).exit_anim == kind
            assert panel._wind_direction_field.isHidden() == (kind != "wind_dissolve")
        panel.set_style(Style(exit_anim="fade", section_edge_anim_enabled=True,
                              section_tail_anim="wind_dissolve", wind_exit_direction="up"))
        assert not panel._wind_direction_field.isHidden()
        direction = panel._wind_direction_combo
        direction.setCurrentIndex(direction.findData("down"))
        assert panel.subtitle_style.wind_exit_direction == "down"
        assert panel._section_tail_anim_combo.property("windDirection") == "down"
        panel._section_edge_check.setChecked(False)
        assert panel._wind_direction_field.isHidden()
        assert style_from_dict({}).wind_exit_direction == "writing"
        assert style_from_dict({"wind_exit_direction": []}).wind_exit_direction == "writing"
    finally:
        panel.close()
        panel.deleteLater()


def test_line_override_preserves_wind_without_changing_other_lines(qapp):
    """行级可选反向风，也可以明确恢复继承全局风向。"""
    style = Style(exit_anim="wind_dissolve", wind_exit_direction="right")
    override = LineAnimationOverride(exit_anim="wind_dissolve", wind_exit_direction="left", exit_duration_ms=800)
    dialog = _LineAnimationDialog(style, override)
    try:
        assert dialog._wind_combo.currentData() == "left"
        assert dialog._exit_combo.property("windDirection") == "left"
        saved = line_animation_override_to_dict(dialog.animation_override())
        restored = line_animation_override_from_dict(saved)
        line = TimingLine(chars=[], animation_override=restored)
        assert style_with_line_animation(style, line).wind_exit_direction == "left"
        assert style_with_line_animation(style, replace(line, animation_override=None)).wind_exit_direction == "right"
        dialog._wind_combo.setCurrentIndex(dialog._wind_combo.findData("inherit"))
        assert "wind_exit_direction" not in line_animation_override_to_dict(dialog.animation_override())
        for kind in VISUAL_EXIT_LABELS:
            dialog._exit_combo.setCurrentIndex(dialog._exit_combo.findData(kind))
            assert dialog.animation_override().exit_anim == kind
    finally:
        dialog.close()
        dialog.deleteLater()


def _frame(kind, phase, direction="right"):
    """绘制两条不同高度的带色墨迹，涵盖正文/注音的实际透明空隙。"""
    image = QImage(200, 130, QImage.Format.Format_RGBA8888_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    def draw(p):
        p.fillRect(50, 34, 76, 12, QColor("#FA90AA"))
        p.fillRect(40, 55, 120, 41, QColor("#AADDFF"))
    try:
        paint_visual_exit_layer(painter, draw, kind, phase, 48, direction=direction)
    finally:
        painter.end()
    data = image.constBits().asstring(image.sizeInBytes())
    return np.frombuffer(data, np.uint8).reshape(image.height(), image.width(), 4)


def test_painter_exits_have_distinct_midframes_and_preserve_zero_and_end(qapp):
    """四种渲染在相同的原图与时刻应有不同结果，回拖到同一时刻逐像素一致。"""
    bare = _frame("digital_dissolve", 0)
    middle = []
    for kind in VISUAL_EXIT_LABELS:
        start, mid, stop = (_frame(kind, phase) for phase in (0, .54, 1))
        assert np.array_equal(start, bare)
        assert not stop.any()
        assert mid[..., 3].any() and not np.array_equal(mid, bare)
        assert np.array_equal(mid, _frame(kind, .54))
        middle.append(mid.tobytes())
    assert len(set(middle)) == len(VISUAL_EXIT_LABELS)
    # 数字方块只能原地熄灭；用空间掩码验证没有把颗粒向外甩出。
    digital = _frame("digital_dissolve", .54)
    assert np.all((digital == bare).all(axis=2) | (digital == 0).all(axis=2))
    early_digital = _frame("digital_dissolve", .20)
    assert not ((digital[..., 3] > 0) & (early_digital[..., 3] == 0)).any()
    variants = [_frame("wind_dissolve", .6, direction).tobytes() for direction in ("left", "right", "up", "down")]
    assert len(set(variants)) == 4
    assert exit_progress(900, 1000, 1300, 800) == 0
    assert exit_progress(1150, 1000, 1300, 800) == .5
    assert exit_progress(1400, 1000, 1300, 800) == 1


@pytest.mark.parametrize("key", tuple(VISUAL_EXIT_LABELS))
def test_visual_exit_hover_animates_and_seeks(qapp, key):
    """实际菜单画布渲染同一句带注音样词，检查中间帧、静止帧和回拖。"""
    canvas = AnimationPreviewCanvas("exit", key)
    try:
        canvas.set_phase(.12)
        before = canvas.grab().toImage()
        canvas.set_phase(.53)
        mid = canvas.grab().toImage()
        canvas.set_phase(.60)
        assert canvas.grab().toImage() != mid != before
        canvas.set_phase(.53)
        assert canvas.grab().toImage() == mid
    finally:
        canvas.close()
        canvas.deleteLater()
