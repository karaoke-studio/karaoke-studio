"""合并项应逐个演示样式，悬停期间工程仍保留原效果 ID。"""
from contextlib import contextmanager

import pytest
from PyQt6.QtCore import QEvent, QTimer
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import QApplication, QLabel, QWidget

from krok_helper.subtitle_render.domain.effect_catalog import (
    ENTRY_ANIMATION_GROUPS, EXIT_ANIMATION_GROUPS, effect_family, effect_options,
)
from krok_helper.subtitle_render.frontend.properties.controls.effect_preview import make_effect_preview_combo
from krok_helper.subtitle_render.frontend.properties.controls.effect_variants import make_variant_field
from krok_helper.subtitle_render.frontend.properties.controls.grouped_animation_combo import GroupedAnimationComboBox


@contextmanager
def _effect_menu(scope, saved_id):
    """按属性面板的正常流程回填旧 ID，再构造主菜单和样式栏。"""
    panel = QWidget()
    if scope in ("entry", "exit"):
        groups = ENTRY_ANIMATION_GROUPS if scope == "entry" else EXIT_ANIMATION_GROUPS
        main = GroupedAnimationComboBox(groups, panel)
    else:
        main = make_effect_preview_combo(scope, panel)
    for label, key in effect_options(scope):
        main.addItem(label, key)
    field = make_variant_field(main, scope)
    main.setCurrentIndex(main.findData(saved_id))
    menu = main.build_grouped_menu() if scope in ("entry", "exit") else main.build_preview_menu()
    try:
        yield main, field.combo, menu
    finally:
        menu.close()
        panel.close()
        panel.deleteLater()


def _row(menu, label):
    """从可见主列表中找唯一入口，也能发现同组被意外重复列出的回归。"""
    matches = [
        index for index in range(menu.view.count())
        if menu.view.item(index).text() == label and not menu.view.item(index).isHidden()
    ]
    assert len(matches) == 1, (label, matches)
    return matches[0]


def _canvas_key(popover):
    """入退场与唱字样片各自公开的画布 ID，跟标题文字独立核对。"""
    canvas = popover.canvas
    return canvas.anim_key if hasattr(canvas, "anim_key") else canvas.effect_key


def _title(popover):
    """只检查用户实际看到的预览标题。"""
    return next(label.text() for label in popover.findChildren(QLabel)
                if label.objectName().endswith("Title"))


@pytest.mark.parametrize("scope", ("entry", "exit", "sing_fx", "scanline_effect"))
def test_loading_does_not_consume_animation_or_family_time(qapp, monkeypatch, scope):
    from PyQt6.QtGui import QImage

    from krok_helper.subtitle_render.frontend.properties.controls import skia_thumbnail_service as thumbnails
    from krok_helper.subtitle_render.native.skia_thumbnails import crop_loop

    service = thumbnails.SkiaThumbnailService()
    monkeypatch.setattr(thumbnails, "_SERVICE", service)
    monkeypatch.setattr(service, "enabled", lambda: True)
    monkeypatch.setattr(service, "request", lambda key, clip: None)
    with _effect_menu(scope, "snow_solid") as (main, _, menu):
        family = effect_family(scope, "snow_solid")
        row = _row(menu, family.title)
        pop = menu.preview_for_row(row)
        canvas = pop.canvas
        slot = canvas._skia
        timer = menu.findChild(QTimer, "EffectFamilyPreviewTimer")
        key = slot.key
        assert slot.loading and not timer.isActive()
        canvas._on_tick()
        canvas.grab()
        assert canvas._phase == 0 and canvas._last_status == ("正在渲染…", False)
        service.clipReady.emit("previous row")
        assert slot.loading and not timer.isActive()

        image = QImage(4, 2, QImage.Format.Format_RGBA8888)
        image.fill(0)
        service._frames[key] = crop_loop({0: image}, (4, 2))
        service.clipReady.emit(key)
        assert slot.ready and not slot.loading and timer.isActive()
        canvas._on_tick()
        assert canvas._phase > 0
        timer.timeout.emit()
        assert slot.loading and not timer.isActive()
        service.clipFailed.emit(slot.key)
        canvas.grab()
        assert not slot.loading and canvas._last_status == ("预览失败", False)
        assert timer.isActive()

        menu.hide_preview()
        menu.preview_for_row(row)
        assert slot.ready and timer.isActive()
        timer.timeout.emit()
        menu.hide_preview()
        service.clipFailed.emit(slot.key)
        assert not timer.isActive()
        assert main.currentData() == "snow_solid"


@pytest.mark.parametrize(("scope", "saved_id"), (
    ("entry", "rise"), ("entry", "heart"), ("entry", "snow_solid"),
    ("exit", "rise"), ("exit", "heart"), ("exit", "snow_solid"),
    ("sing_fx", "twinkle_classic"), ("sing_fx", "heart"), ("sing_fx", "snow_solid"),
    ("scanline_effect", "snow_solid"),
))
def test_hover_plays_every_family_member_without_writing(qapp, skia_clips, scope, saved_id):
    """旧工程从已选样式开始播放，画面和标题一起循环，点击仍保留已选样式。"""
    family = effect_family(scope, saved_id)
    variants = family.variants
    start = next(i for i, (key, _) in enumerate(variants) if key == saved_id)
    with _effect_menu(scope, saved_id) as (main, picker, menu):
        writes = QSignalSpy(main.currentIndexChanged)
        popover = menu.preview_for_row(_row(menu, family.title))
        timer = menu.findChild(QTimer, "EffectFamilyPreviewTimer")
        assert timer is not None and timer.isActive()
        frames = []
        for step in range(len(variants)):
            position = (start + step) % len(variants)
            key, label = variants[position]
            assert _canvas_key(popover) == key
            title = _title(popover)
            assert family.title in title and label in title
            assert f"{position + 1}/{len(variants)}" in title

            # 样片只由 Skia 绘制：核对每个样式都请求了自己的片段，
            # 避免只有标题和 ID 在变、实际画面始终相同。
            clip = skia_clips(popover.canvas)
            assert clip is not None and key in clip and clip not in frames
            frames.append(clip)
            timer.timeout.emit()
        assert _canvas_key(popover) == saved_id

        # 在预览刚切到另一个样式时点击，选择值仍由原来的菜单动作决定。
        timer.timeout.emit()
        assert _canvas_key(popover) != saved_id
        menu.action_for_combo_index(main.currentIndex()).trigger()
        assert main.currentData() == picker.currentData() == saved_id
        assert len(writes) == 0

        # 使用真实视口的离开事件，确保隐藏样片的同时停掉轮播。
        QApplication.sendEvent(menu.view.viewport(), QEvent(QEvent.Type.Leave))
        assert not timer.isActive() and not popover.isVisible()
        concrete_menu = picker.build_preview_menu()
        try:
            for key, label in variants:
                concrete = concrete_menu.preview_for_row(_row(concrete_menu, label))
                assert _canvas_key(concrete) == key and label in _title(concrete)
                concrete_timer = concrete_menu.findChild(QTimer, "EffectFamilyPreviewTimer")
                assert concrete_timer is None or not concrete_timer.isActive()
        finally:
            concrete_menu.close()
        assert main.currentData() == saved_id and len(writes) == 0


@pytest.mark.parametrize("scope", ("entry", "exit", "sing_fx", "scanline_effect"))
def test_hovering_another_row_replaces_family_and_keeps_default_action(qapp, scope):
    """从其他效果移入新组时从首项演示；换行后停播，点击新组只提交默认值。"""
    saved_id = "none"
    with _effect_menu(scope, saved_id) as (main, _picker, menu):
        writes = QSignalSpy(main.currentIndexChanged)
        family = effect_family(scope, "snow_solid")
        first_id, second_id = (v[0] for v in family.variants[:2])
        popover = menu.preview_for_row(_row(menu, family.title))
        timer = menu.findChild(QTimer, "EffectFamilyPreviewTimer")
        assert timer is not None and timer.isActive()
        assert _canvas_key(popover) == first_id
        timer.timeout.emit()
        assert _canvas_key(popover) == second_id

        if scope in ("entry", "exit"):
            menu.set_category("basic")
            assert not popover.isVisible() and not timer.isActive()
            menu.set_category("all")

        # 第一层另一个合并项拥有独立序列；扫字线只有一组，直接切单项。
        if scope != "scanline_effect":
            other = effect_family(scope, "heart")
            popover = menu.preview_for_row(_row(menu, other.title))
            assert _canvas_key(popover) == other.variants[0][0]
            timer.timeout.emit()
            assert _canvas_key(popover) == other.variants[1][0]
        popover = menu.preview_for_row(_row(menu, main.currentText()))
        assert _canvas_key(popover) == saved_id and not timer.isActive()
        assert len(writes) == 0

        menu.preview_for_row(_row(menu, family.title))
        timer.timeout.emit()
        menu.action_for_combo_index(main.findData(first_id)).trigger()
        assert main.currentData() == first_id and len(writes) == 1
