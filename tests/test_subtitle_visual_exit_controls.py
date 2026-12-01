"""四种独立退场的菜单、工程读写和 QPainter 样片回归。"""
from dataclasses import replace

import numpy as np
import pytest
from PyQt6.QtCore import QRect, Qt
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


def test_visual_entries_are_available_globally_for_section_heads_and_per_line(qapp):
    """入场可独立选择；重开工程和单行对话框后，入退场和风向均能恢复。"""
    panel = PropertyPanel()
    dialog = _LineAnimationDialog(Style(), LineAnimationOverride(exit_anim="glow_out"))
    try:
        panel.set_style(Style(exit_anim="glow_out", section_edge_anim_enabled=True))
        entry, head = panel._entry_anim_combo, panel._section_head_anim_combo
        for kind, label in VISUAL_EXIT_LABELS.items():
            for combo in (entry, head, dialog._entry_combo):
                assert combo.findData(kind) >= 0
                assert combo.itemText(combo.findData(kind)) == label
                combo.setCurrentIndex(combo.findData(kind))
            saved = style_from_dict(style_to_dict(panel.subtitle_style))
            assert (saved.entry_anim, saved.section_head_anim, saved.exit_anim) == (kind, kind, "glow_out")
            override = line_animation_override_from_dict(line_animation_override_to_dict(dialog.animation_override()))
            assert (override.entry_anim, override.exit_anim) == (kind, "glow_out")
            assert dialog._wind_combo.isHidden()

        head.setCurrentIndex(head.findData("wind_dissolve"))
        assert panel._wind_direction_field.isHidden()
        panel._section_edge_check.setChecked(False)
        assert panel._wind_direction_field.isHidden()
        entry.setCurrentIndex(entry.findData("wind_dissolve"))
        assert panel._wind_direction_field.isHidden()
        # 同一句可由左往右入场、向上退场；只有选中风化退场才显示风向设置。
        exit_combo = panel._exit_anim_combo
        exit_combo.setCurrentIndex(exit_combo.findData("wind_dissolve"))
        assert not panel._wind_direction_field.isHidden()
        panel._wind_direction_combo.setCurrentIndex(panel._wind_direction_combo.findData("up"))
        assert exit_combo.property("windDirection") == "up"
        panel._wind_direction_combo.setCurrentIndex(panel._wind_direction_combo.findData("writing"))
        panel._update_style(vertical=True)
        assert exit_combo.property("windDirection") == "down"
        dialog._entry_combo.setCurrentIndex(dialog._entry_combo.findData("wind_dissolve"))
        assert dialog._wind_combo.isHidden()
        dialog._exit_combo.setCurrentIndex(dialog._exit_combo.findData("wind_dissolve"))
        assert not dialog._wind_combo.isHidden()
        dialog._wind_combo.setCurrentIndex(dialog._wind_combo.findData("down"))
        assert dialog._exit_combo.property("windDirection") == "down"
        assert dialog.animation_override().wind_exit_direction == "down"
    finally:
        for widget in (panel, dialog):
            widget.close()
            widget.deleteLater()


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


@pytest.mark.parametrize(("effect", "prefix", "property_name"), [
    ("wind_dissolve", "wind", "windDirection"),
    ("burn_erosion", "burn", "burnDirection"),
])
def test_line_edits_and_restores_each_animation_phase(qapp, effect, prefix, property_name):
    """单行可反向进出，暂时换动画后保留方向，恢复继承时只清除所选阶段。"""
    dialog = _LineAnimationDialog(Style(), LineAnimationOverride(entry_anim=effect, exit_anim=effect))
    try:
        entry_field, exit_field = f"{prefix}_entry_direction", f"{prefix}_exit_direction"
        entry = dialog._animation_direction_combos[entry_field]
        leave = dialog._animation_direction_combos[exit_field]
        assert not entry.isHidden() and not leave.isHidden()
        entry.setCurrentIndex(entry.findData("left"))
        leave.setCurrentIndex(leave.findData("up"))
        assert dialog._entry_combo.property(property_name) == "left"
        assert dialog._exit_combo.property(property_name) == "up"
        dialog._entry_combo.setCurrentIndex(dialog._entry_combo.findData("fade"))
        assert entry.isHidden() and not leave.isHidden()
        dialog._entry_combo.setCurrentIndex(dialog._entry_combo.findData(effect))
        restored = line_animation_override_from_dict(line_animation_override_to_dict(dialog.animation_override()))
        assert getattr(restored, entry_field) == "left" and getattr(restored, exit_field) == "up"
        leave.setCurrentIndex(leave.findData("inherit"))
        saved = line_animation_override_to_dict(dialog.animation_override())
        assert saved[entry_field] == "left" and exit_field not in saved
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


@pytest.mark.parametrize("key", ("digital_dissolve", "crystal_shatter"))
def test_visual_entry_hover_matches_reverse_exit_ink(qapp, key):
    """截取带注音歌词，剔除底部独立的循环进度条，逐帧核对倒放画面。"""
    entry = AnimationPreviewCanvas("entry", key)
    exit_ = AnimationPreviewCanvas("exit", key)
    stage = QRect(0, 0, entry.width(), entry.height() - 12)
    try:
        frames = []
        for progress in (.18, .5, .82):
            entry.set_phase(.07 + .55 * progress)
            exit_.set_phase(.24 + .55 * (1.0 - progress))
            frame = entry.grab(stage).toImage()
            assert frame == exit_.grab(stage).toImage()
            frames.append(frame)
        assert frames[0] != frames[1] != frames[2]
    finally:
        for canvas in (entry, exit_):
            canvas.close()
            canvas.deleteLater()


@pytest.mark.parametrize("key", ("wind_dissolve", "burn_erosion"))
def test_directional_hover_follows_selected_entry_direction(qapp, key):
    """在相同相位调换入场方向，菜单样片应从屏幕另一侧开始显字。"""
    canvas = AnimationPreviewCanvas("entry", key)
    stage = QRect(0, 0, canvas.width(), canvas.height() - 12)

    def rgb(phase):
        canvas.set_phase(phase)
        image = canvas.grab(stage).toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        data = image.constBits().asstring(image.sizeInBytes())
        return np.frombuffer(data, np.uint8).reshape(image.height(), image.width(), 4)[..., :3].astype(np.int16)

    try:
        blank, full = rgb(0), rgb(.7)
        mid_phase = .07 + .55 * .5
        attr = "wind_direction" if key == "wind_dissolve" else "burn_direction"
        # 以空场为基准消除背景、基准线和边框，只比较最终字形左右两半的笔画像素。
        ink = np.abs(full - blank).max(axis=2) > 50
        half = ink.shape[1] // 2
        for direction, sign in (("right", 1), ("left", -1)):
            setattr(canvas, attr, direction)
            mid_ink = np.abs(rgb(mid_phase) - blank).max(axis=2) > 50
            left = mid_ink[:, :half][ink[:, :half]]
            right = mid_ink[:, half:][ink[:, half:]]
            assert left.size and right.size
            assert sign * (left.mean() - right.mean()) > .25
    finally:
        canvas.close()
        canvas.deleteLater()
