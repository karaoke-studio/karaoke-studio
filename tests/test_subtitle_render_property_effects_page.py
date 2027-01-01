"""Focused construction contracts for the subtitle effects-property page."""

from __future__ import annotations

from types import SimpleNamespace

from dataclasses import replace

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QLabel, QPushButton

from krok_helper.subtitle_render.frontend.properties.controls.inputs import (
    CanvasSliderSpinBox,
)
from krok_helper.subtitle_render.frontend.properties.controls.grouped_animation_combo import (
    ENTRY_ANIMATION_GROUPS,
    EXIT_ANIMATION_GROUPS,
    GroupedAnimationComboBox,
)
from krok_helper.subtitle_render.frontend.properties.pages.effects import (
    EffectsPropertyPageBuilder,
)
from krok_helper.subtitle_render.frontend.properties.pages.timing import timing_spin
from krok_helper.subtitle_render.domain.timing import PostFilterEntry
from post_filter_fixture import filter_style, first_filter


class _Host:
    def __init__(self) -> None:
        self.updates: list[dict[str, object]] = []
        self._style = SimpleNamespace(
            stroke_flash_color="#FFFFFF",
            volume_fill_color="#101010",
            volume_stroke_color="#202020",
            volume_overlay_fill_color="#303030",
            volume_overlay_stroke_color="#404040",
            lit_fill_color="#505050",
            lit_stroke_color="#606060",
        )

    def _update_style(self, _force_global: bool = False, **changes) -> None:
        # 与真实宿主同签名：``_force_global`` 是编辑作用域开关，不算样式字段。
        self.updates.append(changes)

    def _scanline_base_px(self, value: int) -> int:
        # 真实宿主按当前输出高度把编辑值折算回 1080 基准;桩默认 1080 画布,
        # 换算为恒等,路由契约测试只关心字段名与数值流向。
        return value

    def _choose_lit_image(self) -> None:
        self.updates.append({"lit_image_path": "chosen"})

    def _clear_lit_image(self) -> None:
        self.updates.append({"lit_image_path": ""})

    # 与真实宿主同名的文件选择入口：builder 只做信号接线，桩里给空实现即可。
    def _choose_scanline_image(self) -> None:
        pass

    def _clear_scanline_image(self) -> None:
        pass

    def _choose_line_band_image(self) -> None:
        pass

    def _clear_line_band_image(self) -> None:
        pass

    def _on_section_edge_toggled(self, checked: bool) -> None:
        # 真实宿主还读 self._style；builder 契约测试只关心启用联动与字段路由。
        self._section_head_anim_combo.setEnabled(checked)
        self._section_tail_anim_combo.setEnabled(checked)
        self._section_edge_both_check.setEnabled(checked)
        self._update_style(section_edge_anim_enabled=checked)

    def _on_section_edge_both_toggled(self, checked: bool) -> None:
        self._update_style(section_edge_both_animations=checked)

    def _on_fx_target_changed(self, target: str) -> None:
        self.updates.append({"_fx_target": target})

    def _on_fx_color_mode_changed(self, mode) -> None:
        self._update_style(fx_target_color_mode=mode)

    def _on_fx_role_name_changed(self, name) -> None:
        self._update_style(fx_target_role_name=name)

    def _on_fx_layers_changed(self, layers) -> None:
        self._update_style(fx_target_layers=layers)

    def _on_fx_size_changed(self, value: int) -> None:
        self._update_style(fx_target_size=value)

    def _on_fx_count_changed(self, value: int) -> None:
        self._update_style(fx_target_count=value)

    def _on_fx_speed_changed(self, value: int) -> None:
        self._update_style(fx_target_speed=value)

    def _fx_color_button(self, slot: str, color: str):
        button = QPushButton(color)
        button.setObjectName(slot)
        return button

    def _color_button(self, field: str, color: str):
        button = QPushButton(color)
        button.setObjectName(field)
        return button

    _global_color_button = _color_button


def test_grouped_animation_combos_categorize_and_filter_all_options(qapp) -> None:
    host = _Host()
    # The section owns the child widgets. Keep it alive as the real panel does.
    _section = EffectsPropertyPageBuilder(host).make_animation_section()

    for combo, expected_groups in (
        (host._entry_anim_combo, ENTRY_ANIMATION_GROUPS),
        (host._exit_anim_combo, EXIT_ANIMATION_GROUPS),
        (host._section_head_anim_combo, ENTRY_ANIMATION_GROUPS),
        (host._section_tail_anim_combo, EXIT_ANIMATION_GROUPS),
    ):
        assert isinstance(combo, GroupedAnimationComboBox)
        assert combo.animation_groups == expected_groups

        menu = combo.build_grouped_menu()
        # 主菜单只列一次同族动画，另有独立的「无」。
        keys = [key for group in expected_groups for key in group.values]
        assert len(keys) == len(set(keys))
        assert set(keys) == {combo.itemData(i) for i in range(combo.count())} - {"none"}
        char_count = 8 if expected_groups == ENTRY_ANIMATION_GROUPS else 9
        counts = {"basic": 8, "char": char_count, "shape": 7, "sword": 12, "dissolve": 9,
                  "morph": 11, "signal": 10, "light": 11, "particle": 8}
        assert [group.key for group in expected_groups] == list(counts)
        expected_count = sum(counts.values()) + 1
        assert len(menu.visible_option_texts()) == expected_count
        assert menu.visible_row_count() == expected_count + len(expected_groups)
        assert {"整行移动", "符号飘出", "飘舞"} <= set(menu.visible_option_texts())
        assert combo.findData("random_zoom") != -1
        assert combo.itemText(combo.findData("random_zoom")) == "随机缩放"

        # Filtering by each category shows only that group's animations and hides headers.
        for group in expected_groups:
            menu.set_category(group.key)
            assert menu.active_category == group.key
            visible = set(menu.visible_option_texts())
            assert len(menu.visible_option_texts()) == counts[group.key]
            assert menu.visible_row_count() == counts[group.key]
            if group.key == "basic":
                assert "布丁回弹" in visible
                phase_options = {"弹性下落", "轻盈上浮", "弹性放大"} if expected_groups == ENTRY_ANIMATION_GROUPS else {
                    "下坠", "上浮", "弹性收缩"}
                assert phase_options <= visible
            if group.key == "char":
                assert {"风铃轻摇", "潮汐起落", "琴弦拨动"} <= visible
            if group.key == "shape":
                assert {"随机缩放", "黑洞引力", "空间折叠", "水面折射", "镜面翻转"} <= visible
            if group.key == "sword":
                assert visible == {
                    "次元斩", "居合斩", "燕返", "二刀流", "弦月斩", "剑雨", "断空斩",
                    "墨斩", "雷切", "穿云箭", "剑刃风暴", "雪月花",
                }
            if group.key == "dissolve":
                assert {"噪点溶解", "风化消散", "燃烧侵蚀", "冰晶破碎", "墨水晕染", "撕纸", "水波凝聚", "水中墨流"} <= visible
            if group.key == "morph":
                assert visible == {
                    "羽毛爆散", "花瓣爆散", "蝶群纷飞", "蒲公英飘散", "泡沫幻灭", "流萤夜舞", "千纸鹤", "金箔飞散",
                    "光丝抽离", "线香花火", "玻璃风铃",
                }
            if group.key == "signal":
                assert visible == {
                    "CRT 开关机", "信号劫持", "VHS 倒带", "全息投影", "车站翻牌", "磁带失真",
                    "数据解码", "乱码重组", "数字解体", "像素重构",
                }
            if group.key == "light":
                assert visible == {
                    "镜头对焦", "长曝光", "逆光显影", "棱镜色散", "胶片烧录", "月食", "霓虹灯管", "平安夜钟声",
                    "树隙光", "列车掠影", "月光显影",
                }
            if group.key == "particle":
                assert {"星光闪烁", "涟漪光环", "符号飘出", "飘舞", "星尘消散", "幻彩星尘"} <= visible

        menu.set_category("all")
        assert len(menu.visible_option_texts()) == expected_count
        menu.close()
        menu.deleteLater()

    # Clicking an action whose grouped order differs from underlying item order
    # still routes to the exact model field value.
    entry_menu = host._entry_anim_combo.build_grouped_menu()
    glow_idx = host._entry_anim_combo.findData("glow_in")
    action = entry_menu.action_for_combo_index(glow_idx)
    assert action is not None
    action.trigger()
    assert host._entry_anim_combo.currentData() == "glow_in"
    assert host.updates[-1] == {"entry_anim": "glow_in"}
    entry_menu.close()
    entry_menu.deleteLater()
    qapp.processEvents()


def test_animation_categories_preserve_independent_role_actions() -> None:
    from krok_helper.subtitle_render.domain.effect_catalog import ROLE_ENTRY_OPTIONS, ROLE_EXIT_OPTIONS

    common = {
        "fade", "char_fade", "char_drip", "spin_flip", "utopia", "random_zoom", "drop", "float", "pop",
        "sparkle", "ripple", "note", "heart", "flame", "feather", "lightning", "petal", "snow", "snow_solid",
    }
    assert {key for _, key in ROLE_ENTRY_OPTIONS} == common | {"tracking_in", "wave_in", "stretch_in", "star_drop"}
    assert {key for _, key in ROLE_EXIT_OPTIONS} == common | {
        "scatter_out", "converge_out", "stretch_out", "star_return", "candle_out",
    }


def test_animation_search_combines_category_and_variant_without_writing_until_enter(qapp) -> None:
    from PyQt6.QtGui import QInputMethodEvent
    from PyQt6.QtTest import QTest

    host = _Host()
    section = EffectsPropertyPageBuilder(host).make_animation_section()
    combo = host._entry_anim_combo
    combo.setCurrentIndex(combo.findData("heart"))
    host.updates.clear()
    menu = combo.build_grouped_menu()
    try:
        menu.exec(combo.mapToGlobal(combo.rect().bottomLeft()))
        qapp.processEvents()
        assert menu.windowType() == Qt.WindowType.Tool
        assert menu._search.geometry().bottom() < menu.tab_strip.y()
        assert menu.tab_strip.geometry().bottom() < menu.view.viewport().y()
        full_height = menu.height()
        event = QInputMethodEvent()
        event.setCommitString("雪花")
        qapp.sendEvent(menu._search, event)
        assert menu.visible_option_texts() == ["飘舞 · 雪花（镂空）", "飘舞 · 雪花（实心）"]
        assert menu.height() < full_height
        pop = menu.preview_for_row(menu.view.currentRow())
        assert pop.canvas.anim_key == "snow"
        QTest.mouseClick(menu.tab_strip.buttons()["basic"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert not pop.isVisible()
        assert not menu.visible_option_texts()
        assert menu._empty_hint.isVisible()
        QTest.keyClick(menu._search, Qt.Key.Key_Return)
        assert menu.isVisible()
        QTest.mouseClick(menu.tab_strip.buttons()["particle"], Qt.MouseButton.LeftButton)
        assert menu._search.text() == "雪花"
        menu._search.clear()
        assert "飘舞" in menu.visible_option_texts()
        assert menu.visible_row_count() == 8
        assert menu.row_animation_key(menu.view.currentRow()) == "heart"
        menu._search.setText("雪花")
        QTest.keyClick(menu._search, Qt.Key.Key_Down)
        assert menu.row_animation_key(menu.view.currentRow()) == "snow_solid"
        assert combo.currentData() == "heart" and not host.updates
        QTest.keyClick(menu._search, Qt.Key.Key_Return)
        assert not menu.isVisible()
        assert combo.currentData() == combo.variant_field.combo.currentData() == "snow_solid"
        assert host.updates == [{"entry_anim": "snow_solid"}]
    finally:
        menu.close()
        section.close()


def test_animation_preview_covers_all_entry_and_exit_options_with_sample_lyric(qapp) -> None:
    """全部入退场存档 ID 都能选择对应样片，并产生跨相位可见变化。"""
    from krok_helper.subtitle_render.frontend.properties.controls.animation_preview import (
        ANIMATION_PREVIEW_LYRIC,
        AnimationPreviewCanvas,
        ENTRY_ANIMATION_META,
        EXIT_ANIMATION_META,
    )
    from krok_helper.subtitle_render.frontend.properties.pages.effects import (
        ENTRY_ANIMATION_OPTIONS,
        EXIT_ANIMATION_OPTIONS,
    )

    assert ANIMATION_PREVIEW_LYRIC == "渇いた 心で駆け抜ける"

    for direction, options, meta_table in (
        ("entry", ENTRY_ANIMATION_OPTIONS, ENTRY_ANIMATION_META),
        ("exit", EXIT_ANIMATION_OPTIONS, EXIT_ANIMATION_META),
    ):
        option_keys = {key for _label, key in options}
        assert option_keys <= set(meta_table)
        canvas = AnimationPreviewCanvas(direction, "fade")
        for _label, key in options:
            canvas.set_animation(direction, key)
            # Entry: phase 0.03 = empty, 0.34 = mid-entry, 0.76 = hold.
            # Exit:  phase 0.12 = hold,  0.52 = mid-exit,  0.85 = empty.
            phase_a, phase_b = (0.34, 0.76) if direction == "entry" else (0.12, 0.52)
            if key == "none":
                phase_a, phase_b = (0.03, 0.76) if direction == "entry" else (0.12, 0.85)
            canvas.set_phase(phase_a)
            img_a = canvas.grab().toImage()
            canvas.set_phase(phase_b)
            img_b = canvas.grab().toImage()
            assert not img_a.isNull() and not img_b.isNull()
            assert img_a != img_b, f"{direction}/{key} should animate visibly across phases"
        canvas.deleteLater()
        qapp.processEvents()


def test_grouped_animation_menu_hover_shows_switches_and_hides_preview(qapp) -> None:
    """悬停下拉列表项弹出无焦点动画预览卡片，切换/分类/关闭菜单时同步联动并清理。"""
    from PyQt6.QtCore import Qt

    host = _Host()
    _section = EffectsPropertyPageBuilder(host).make_animation_section()

    for combo, expected_dir, sample_key_a, sample_key_b in (
        (host._entry_anim_combo, "entry", "random_zoom", "lightning"),
        (host._exit_anim_combo, "exit", "scatter_out", "flame"),
    ):
        menu = combo.build_grouped_menu()
        try:
            assert menu.direction == expected_dir
            menu.show()
            qapp.processEvents()

            row_header = next(
                row for row in range(menu.view.count()) if menu.row_animation_key(row) == ""
            )
            row_a = next(
                row for row in range(menu.view.count()) if menu.row_animation_key(row) == sample_key_a
            )
            row_b = next(
                row for row in range(menu.view.count()) if menu.row_animation_key(row) == sample_key_b
            )

            # Group header rows do not open a preview popover.
            assert menu.preview_for_row(row_header) is None
            assert menu.preview_popover() is None

            # Hovering an animation row opens the parentless, mouse-transparent popover.
            pop = menu.preview_for_row(row_a)
            qapp.processEvents()
            assert pop is not None
            assert pop.parent() is None
            assert pop.isVisible()
            assert pop.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            assert pop.canvas.direction == expected_dir
            assert pop.canvas.anim_key == sample_key_a
            assert pop.canvas.is_animating()

            # Moving to another option updates the same popover immediately.
            pop_b = menu.preview_for_row(row_b)
            qapp.processEvents()
            assert pop_b is pop
            assert pop.canvas.anim_key == sample_key_b
            assert pop.isVisible()

            # Switching category hides the active preview.
            menu.set_category("particle")
            qapp.processEvents()
            assert not pop.isVisible()
            assert not pop.canvas.is_animating()

            # Re-showing then closing the menu hides and stops the animation cleanly.
            menu.set_category("all")
            menu.preview_for_row(row_a)
            qapp.processEvents()
            assert pop.isVisible()
            menu.close()
            qapp.processEvents()
            assert not pop.isVisible()
            assert not pop.canvas.is_animating()
        finally:
            menu.close()
            menu.deleteLater()
            qapp.processEvents()


def test_grouped_animation_menu_hides_preview_when_cursor_moves_away(qapp, monkeypatch) -> None:
    """即使 QMenu 弹窗吞掉 viewport Leave 事件，鼠标移出列表或移到分组头也会立即收起预览。"""
    from PyQt6.QtCore import QPoint
    from krok_helper.subtitle_render.frontend.properties.controls import (
        grouped_animation_combo as gac,
    )

    host = _Host()
    _section = EffectsPropertyPageBuilder(host).make_animation_section()
    menu = host._entry_anim_combo.build_grouped_menu()
    try:
        menu.show()
        qapp.processEvents()

        row_fade = next(
            row for row in range(menu.view.count()) if menu.row_animation_key(row) == "fade"
        )
        row_header = next(
            row for row in range(menu.view.count()) if menu.row_animation_key(row) == ""
        )
        fade_center = menu._row_global_rect(row_fade).center()
        header_center = menu._row_global_rect(row_header).center()
        outside_pos = QPoint(menu.x() - 200, menu.y() - 200)

        # Cursor over fade row -> preview opens and tracks cursor.
        monkeypatch.setattr(gac.QCursor, "pos", staticmethod(lambda: fade_center))
        pop = menu.preview_for_row(row_fade, track_cursor=True)
        qapp.processEvents()
        assert pop is not None and pop.isVisible()
        assert menu._preview_cursor_timer.isActive()

        # Cursor moves outside menu without delivering Leave -> cursor sync hides preview.
        monkeypatch.setattr(gac.QCursor, "pos", staticmethod(lambda: outside_pos))
        menu._sync_preview_with_cursor()
        qapp.processEvents()
        assert not pop.isVisible()
        assert not pop.canvas.is_animating()
        assert not menu._preview_cursor_timer.isActive()

        # Pending preview canceled if cursor already moved onto a non-animation header.
        menu._pending_preview_row = row_fade
        monkeypatch.setattr(gac.QCursor, "pos", staticmethod(lambda: header_center))
        menu._show_pending_preview()
        qapp.processEvents()
        assert not pop.isVisible()
    finally:
        menu.close()
        menu.deleteLater()
        qapp.processEvents()


def test_zoom_pulse_curve_combo_hover_previews_all_levels_and_hides_on_leave(
    qapp, monkeypatch, skia_clips
) -> None:
    """整字放大速度等级（0~5级）下拉项均支持悬停动画预览，且移出即收起。"""
    import pytest
    from PyQt6.QtCore import QPoint, Qt
    from krok_helper.subtitle_render.frontend.properties.controls import (
        animation_preview as ap,
    )

    host = _Host()
    _section = EffectsPropertyPageBuilder(host).make_animation_section()
    combo = host._zoom_pulse_curve_combo
    assert isinstance(combo, ap.ZoomPulseCurveComboBox)

    # Shared singing timing matches the timed God knows... line 1 (with multi-mora checkpoints & breath pause).
    assert "".join(spec.char for spec in ap.ANIMATION_PREVIEW_SING_CHARS) == ap.ANIMATION_PREVIEW_LYRIC
    assert ap.ANIMATION_PREVIEW_SING_CHARS[0].checkpoints_ms == (0, 468)
    assert ap.ANIMATION_PREVIEW_SING_CHARS[0].end_ms == 710
    assert ap.ANIMATION_PREVIEW_SING_CHARS[4].checkpoints_ms == (2607, 2839, 3067)
    assert ap.ANIMATION_PREVIEW_SING_CHARS[4].end_ms == 3273
    assert ap.ANIMATION_PREVIEW_SING_DURATION_MS == 5561
    assert ap.sample_sing_wipe_progress(468, ap.ANIMATION_PREVIEW_SING_CHARS[0]) == pytest.approx(0.5)
    assert ap.sample_sing_wipe_progress(2839, ap.ANIMATION_PREVIEW_SING_CHARS[4]) == pytest.approx(1.0 / 3.0)
    # Per-kana ruby timing matches temp.sug (渇=かわ, 心=こころ, 駆=か, 抜=ぬ).
    assert ap.sample_ruby_kana_progress(234, ap.ANIMATION_PREVIEW_SING_CHARS[0], 0, 2) == pytest.approx(0.5)
    assert ap.sample_ruby_kana_progress(234, ap.ANIMATION_PREVIEW_SING_CHARS[0], 1, 2) == pytest.approx(0.0)
    assert ap.sample_ruby_kana_progress(589, ap.ANIMATION_PREVIEW_SING_CHARS[0], 0, 2) == pytest.approx(1.0)
    assert ap.sample_ruby_kana_progress(589, ap.ANIMATION_PREVIEW_SING_CHARS[0], 1, 2) == pytest.approx(0.5)
    assert [
        (spec.char, spec.ruby)
        for spec in ap.ANIMATION_PREVIEW_SING_CHARS
        if spec.ruby
    ] == [("渇", "かわ"), ("心", "こころ"), ("駆", "か"), ("抜", "ぬ")]

    # All 6 curve levels render distinct frames across phases and visibly differ between linear & high order.
    canvas = ap.ZoomPulseCurvePreviewCanvas(0, 140)
    level_imgs = {}
    for level in range(6):
        canvas.set_curve(level, peak_pct=140)
        canvas.set_phase(0.01)
        img_idle = canvas.grab().toImage()
        canvas.set_phase(0.10)  # Inside the 793ms held 「渇」 syllable where 0 vs 5 diverges sharply.
        img_active = canvas.grab().toImage()
        assert not img_idle.isNull() and not img_active.isNull()
        assert img_idle != img_active
        level_imgs[level] = img_active
    assert level_imgs[0] != level_imgs[5]
    canvas.deleteLater()

    # Hovering menu items shows the preview with live peak_pct and hides when cursor leaves.
    host._zoom_pulse_peak_control.setValue(150)
    menu = combo.build_preview_menu()
    try:
        menu.show()
        qapp.processEvents()
        assert [menu.row_curve_level(i) for i in range(6)] == [0, 1, 2, 3, 4, 5]

        row3_center = menu._row_global_rect(3).center()
        monkeypatch.setattr(ap.QCursor, "pos", staticmethod(lambda: row3_center))
        pop = menu.preview_for_row(3, track_cursor=True)
        qapp.processEvents()
        assert pop is not None
        assert pop.parent() is None
        assert pop.isVisible()
        assert pop.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert pop.canvas.curve_level == 3
        assert pop.canvas.peak_ratio == 1.5
        assert pop.canvas.is_animating()

        # Switch to level 5 immediately.
        pop5 = menu.preview_for_row(5, track_cursor=True)
        qapp.processEvents()
        assert pop5 is pop
        assert pop.canvas.curve_level == 5

        # Applying a real global default Style updates the preview lyric colors (before & after).
        from krok_helper.subtitle_render.domain.models import Style
        from krok_helper.subtitle_render.domain.paint import KaraokeColors, KaraokeColorState, PaintFill

        pop.canvas.set_phase(0.36)
        default_img = skia_clips(pop.canvas)
        assert default_img is not None
        host._style = Style(
            karaoke_colors=KaraokeColors(
                before=KaraokeColorState(
                    text=PaintFill(mode="gradient_vertical", start_color="#FFF7AD", end_color="#FFA9F9"),
                    stroke=PaintFill(color="#1E1B4B"),
                ),
                after=KaraokeColorState(
                    text=PaintFill(mode="gradient_vertical", start_color="#38BDF8", end_color="#34D399"),
                    stroke=PaintFill(color="#0F172A"),
                ),
            ),
            stroke_width_px=6,
            stroke2_enabled=True,
            stroke2_width_px=4,
            decoration_kind="glow",
            glow_after_radius_px=10,
        )
        menu.preview_for_row(5, track_cursor=True)
        pop.canvas.set_phase(0.36)
        qapp.processEvents()
        styled_img = skia_clips(pop.canvas)
        assert styled_img != default_img

        # Moving cursor outside hides preview even without viewport Leave event.
        outside = QPoint(menu.x() - 200, menu.y() - 200)
        monkeypatch.setattr(ap.QCursor, "pos", staticmethod(lambda: outside))
        menu._sync_preview_with_cursor()
        qapp.processEvents()
        assert not pop.isVisible()
        assert not pop.canvas.is_animating()
        assert not menu._preview_cursor_timer.isActive()
    finally:
        menu.close()
        menu.deleteLater()
        qapp.processEvents()


def test_effects_animation_builder_preserves_options_and_layout(qapp) -> None:
    host = _Host()
    section = EffectsPropertyPageBuilder(host).make_animation_section()

    assert section.header.text() == "入场"
    assert section.isAncestorOf(host._entry_anim_combo) and section.isAncestorOf(host._entry_lead_spin)
    # 新增整行动画后，旧存档的 ID 和相对顺序继续有效；两端独立选择。
    for combo, slide, geo, light, particles in (
        (host._entry_anim_combo, "slide_in", ("tracking_in", "wave_in", "stretch_in"), "glow_in", "assemble_in"),
        (host._exit_anim_combo, "slide_out", ("scatter_out", "converge_out", "stretch_out"), "glow_out", "dissolve_out"),
    ):
        ids = [combo.itemData(i) for i in range(combo.count())]
        assert ids == [
            "none", "fade", slide, "pudding_bounce", "rise", "char_fade", "char_drip", "spin_flip",
            "utopia", "noise", *geo, light, particles, "sparkle", "ripple", "note", "heart", "flame",
            "feather", "lightning", "petal", "snow", "snow_solid", "random_zoom",
            "wind_dissolve", "burn_erosion", "digital_dissolve", "crystal_shatter", "crt",
            "signal_glitch", "vhs_rewind", "hologram",
            "data_decode", "text_scramble", "pixel_rebuild", "dimension_slash", "black_hole", "space_fold",
            "water_refraction", "mirror_flip",
            "lens_focus", "long_exposure", "backlight", "prism_dispersion", "film_burn", "eclipse",
            "ink_bleed", "paper_tear", "neon_tube", "water_mist", "stardust", "iridescent_dust",
            "bell_echo", "feather_burst", "petal_burst",
            "butterfly_flight", "dandelion_drift", "bubble_pop",
            "firefly_dance", "paper_crane", "gold_leaf", "light_threads",
            "komorebi", "train_windows", "moonbeam", "senko_hanabi", "sumi_flow", "glass_chime",
            "chime_sway", "tidal_wave", "string_pluck", "split_flap", "tape_warp",
            "iai_slash", "swallow_return", "twin_blades", "crescent_slash", "sword_rain", "rift_slash",
            "ink_slash", "lightning_cut", "piercing_arrow", "blade_storm", "snow_moon_flower",
            *(("star_drop",) if slide == "slide_in" else ("candle_out", "star_return")),
            "drop", "float", "pop",
        ]
        assert combo.itemText(combo.findData("noise")) == "噪点溶解"
        assert combo.itemText(combo.findData("pudding_bounce")) == "布丁回弹"
    # 猫爪只属于唱字装饰；入退场和扫字线各自的目录在本测试中单独核对。
    assert host._fx_sing_combo.findData("paw_stamp") >= 0
    assert host._fx_sing_combo.itemText(host._fx_sing_combo.findData("paw_stamp")) == "猫爪点拍"
    assert host._entry_lead_spin.maximum() == 3000
    assert host._exit_fade_spin.maximum() == 3000
    assert host._entry_lead_spin.toolTip() == "入场动画时长"
    assert host._exit_fade_spin.toolTip() == "退场动画时长"
    assert [
        host._karaoke_anim_combo.itemData(index)
        for index in range(host._karaoke_anim_combo.count())
    ] == [
        "none", "no_wipe", "utopia", "zoom_pulse", "pudding_sing", "bounce", "lift", "swing"
    ]
    assert [
        host._reverse_karaoke_anim_combo.itemData(index)
        for index in range(host._reverse_karaoke_anim_combo.count())
    ] == [
        "inherit", "none", "no_wipe", "utopia",
        "zoom_pulse", "pudding_sing", "bounce", "lift", "swing"
    ]
    assert [
        host._scanline_mode_combo.itemData(index)
        for index in range(host._scanline_mode_combo.count())
    ] == [
        "default",
        "color",
        "brighten",
        "follow_before",
        "follow_after",
        "role",
    ]
    # 扫字线特效：沿锋面发射的装饰粒子档位。
    assert [
        host._scanline_effect_combo.itemData(index)
        for index in range(host._scanline_effect_combo.count())
    ] == [
        "none", "sakura", "feather", "snow", "snow_solid", "star", "note",
    ]
    for selector in (
        host._scanline_scope_pill,
        host._scanline_blend_pill,
    ):
        assert selector.width() <= 300
        for item in selector.items.values():
            assert item.height() == 28
            assert item.icon().isNull()
    # 能量脉冲是独立的扫字线形态，与普通带同时可选。
    assert [
        host._scanline_shape_combo.itemData(index)
        for index in range(host._scanline_shape_combo.count())
    ] == ["band", "energy_pulse", "flame", "bubble", "guiding_star", "image"]
    assert [
        host._scanline_shape_combo.itemText(index)
        for index in range(host._scanline_shape_combo.count())
    ] == ["普通高亮", "能量脉冲", "烈焰棒", "水泡", "引路星", "自定义图片"]
    # 粒子速度调整：项目通用 slider+输入框复合控件，-1000~1000%，默认 0。
    assert isinstance(host._fx_speed_control, CanvasSliderSpinBox)
    assert host._fx_speed_control.input_range() == (-1000, 1000)
    assert host._fx_speed_control.slider_range() == (-1000, 1000)
    assert host._fx_speed_control.value() == 0
    assert host._fx_speed_control.toolTip()
    # 每个特效各有一块设置，互不混放。
    for name, title, controls in (
        ("_exit_section", "退场", (host._exit_anim_combo, host._exit_fade_spin)),
        ("_sing_section", "唱字动画", (
            host._karaoke_anim_combo, host._reverse_karaoke_anim_combo,
            host._wipe_feather_control, host._zoom_pulse_peak_control,
            host._fx_sing_combo, host._fx_speed_control,
            host._stroke_flash_check, host._stroke_flash_color_btn, host._stroke_flash_strength)),
        ("_scanline_section", "扫字线", (
            host._scanline_shape_combo, host._scanline_mode_combo, host._scanline_width_spin,
            host._scanline_glow_spin, host._scanline_effect_combo)),
    ):
        effect = getattr(host, name)
        assert effect.header.text() == title
        for control in controls:
            assert effect.isAncestorOf(control)
    assert host._scanline_enabled_switch.isChecked() is False
    assert host._scanline_scope_pill.currentRouteKey() == "forward"
    # 整字放大速度等级：0（线性）~5 六档下拉，每档带速度说明；默认 1。
    assert [
        host._zoom_pulse_curve_combo.itemData(index)
        for index in range(host._zoom_pulse_curve_combo.count())
    ] == [0, 1, 2, 3, 4, 5]
    assert host._zoom_pulse_curve_combo.itemText(0) == "0级（线性）"
    assert host._zoom_pulse_curve_combo.itemText(1) == "1级（匀速·默认）"
    assert host._zoom_pulse_curve_combo.itemText(3) == "3级（较快）"
    assert host._zoom_pulse_curve_combo.itemText(5) == "5级（极快）"
    # 整字放大倍数：紧随速度等级入网，与粒子速度同款 slider+输入框复合
    # 控件，100~200%，默认 125（历史 1.25×）。
    assert isinstance(host._zoom_pulse_peak_control, CanvasSliderSpinBox)
    assert host._zoom_pulse_peak_control.input_range() == (100, 200)
    assert host._zoom_pulse_peak_control.slider_range() == (100, 200)
    assert host._zoom_pulse_peak_control.value() == 125
    assert host._zoom_pulse_peak_control.toolTip()
    # 扫字线参数永久激活，亮度与角色下拉默认隐藏（默认单独颜色模式），
    # 宿主按模式换成对应的一项，名称随控件一起显示或收起。
    for control in (
        host._scanline_mode_combo,
        host._scanline_width_spin,
        host._scanline_color_btn,
        host._scanline_role_combo,
        host._scanline_glow_spin,
    ):
        assert control.isEnabled()
    assert not host._scanline_color_btn.isHidden()
    assert host._scanline_brightness_spin.isHidden()
    assert host._scanline_role_combo.isHidden()


def test_effects_section_edge_builder_defaults_and_order(qapp) -> None:
    host = _Host()
    _section = EffectsPropertyPageBuilder(host).make_animation_section()

    assert host._section_edge_both_check.text() == "同时设置出入场"
    assert not host._section_edge_check.isChecked()
    assert not host._section_edge_both_check.isChecked()
    # 段首、段尾沿用对应全局目录，顺序和 ID 均可对照。
    for section_combo, global_combo in ((host._section_head_anim_combo, host._entry_anim_combo),
                                        (host._section_tail_anim_combo, host._exit_anim_combo)):
        assert [section_combo.itemData(i) for i in range(section_combo.count())] == [
            global_combo.itemData(i) for i in range(global_combo.count())
        ]
        assert section_combo.findData("pudding_bounce") >= 0
    # 主开关默认关：两个下拉与子开关全部禁用；选项表含默认动画（具体显示值
    # 由 set_style 回显）。
    assert not host._section_head_anim_combo.isEnabled()
    assert not host._section_tail_anim_combo.isEnabled()
    assert not host._section_edge_both_check.isEnabled()
    assert host._section_head_anim_combo.findData("fade") != -1
    assert host._section_tail_anim_combo.findData("fade") != -1

    # 两项段落覆盖同属段首段尾一组，不混进入场、退场自己的样式。
    edges = host._section_edge_group
    assert edges.isAncestorOf(host._section_head_anim_combo)
    assert edges.isAncestorOf(host._section_tail_anim_combo)


def test_effects_section_edge_builder_routes_controls_to_style_fields(qapp) -> None:
    host = _Host()
    _section = EffectsPropertyPageBuilder(host).make_animation_section()

    host._section_edge_check.setChecked(True)
    host._section_edge_both_check.setChecked(True)
    host._section_head_anim_combo.setCurrentIndex(host._section_head_anim_combo.findData("rise"))
    host._section_tail_anim_combo.setCurrentIndex(host._section_tail_anim_combo.findData("slide_out"))
    host._section_head_anim_combo.setCurrentIndex(host._section_head_anim_combo.findData("pudding_bounce"))
    assert host._section_tail_anim_combo.currentData() == "slide_out"

    assert host.updates == [
        {"section_edge_anim_enabled": True},
        {"section_edge_both_animations": True},
        {"section_head_anim": "rise"},
        {"section_tail_anim": "slide_out"},
        {"section_head_anim": "pudding_bounce"},
    ]


def test_effects_animation_builder_routes_controls_to_style_fields(qapp) -> None:
    host = _Host()
    _section = EffectsPropertyPageBuilder(host).make_animation_section()

    host._entry_anim_combo.setCurrentIndex(1)
    host._entry_lead_spin.setValue(250)
    host._exit_anim_combo.setCurrentIndex(2)
    host._exit_fade_spin.setValue(300)
    host._karaoke_anim_combo.setCurrentIndex(1)
    host._reverse_karaoke_anim_combo.setCurrentIndex(2)
    host._scanline_mode_combo.setCurrentIndex(
        host._scanline_mode_combo.findData("brighten")
    )
    host._scanline_width_spin.setValue(24)
    host._scanline_glow_spin.setValue(9)
    host._scanline_brightness_spin.setValue(75)
    host._scanline_shape_combo.setCurrentIndex(
        host._scanline_shape_combo.findData("flame")
    )
    host._scanline_effect_combo.setCurrentIndex(
        host._scanline_effect_combo.findData("snow")
    )
    host._fx_particle_mode_combo.setCurrentIndex(
        host._fx_particle_mode_combo.findData("sakura")
    )
    host._fx_size_spin.setValue(45)
    host._fx_count_spin.setValue(16)
    host._fx_speed_control.setValue(250)

    assert host.updates == [
        {"entry_anim": "fade"},
        {"entry_lead_ms": 250},
        {"exit_anim": "slide_out"},
        {"exit_fade_ms": 300},
        {"karaoke_anim": "no_wipe"},
        {"reverse_karaoke_anim": "no_wipe"},
        {"scanline_mode": "brighten"},
        {"scanline_width_px": 24},
        {"scanline_glow_px": 9},
        {"scanline_brightness_pct": 75},
        {"scanline_shape": "flame"},
        {"scanline_effect": "snow"},
        {"fx_target_size": 45},
        {"fx_target_count": 16},
        {"fx_target_speed": 250},
    ]


def test_effects_lit_builder_preserves_groups_ranges_and_initial_state(qapp) -> None:
    host = _Host()
    section = EffectsPropertyPageBuilder(host).make_lit_section()

    assert section.header.text() == "指示灯"
    assert section.header_switch is host._lit_enabled_switch
    assert list(section.groups) == ["样式", "颜色", "大小与位置", "时间", "转场"]
    assert not section.more.button.isChecked()
    # 圆形/方形/圆角/星型/三种音符 + 图片（素材模式）。
    assert host._lit_style_combo.count() == 8
    assert host._lit_transition_angle_spin.minimum() == -360
    assert host._lit_transition_distance_spin.maximum() == 800
    assert host._lit_stroke_btn.objectName() == "lit_stroke_color"
    # 颜色来源（自选颜色/跟随歌词/借用角色颜色）与自动大小用的「相对字号」；
    # 角色下拉默认隐藏，借用角色颜色时才显示。
    appearance_data = [
        host._lit_appearance_mode_combo.itemData(index)
        for index in range(host._lit_appearance_mode_combo.count())
    ]
    assert appearance_data == ["custom", "auto", "role"]
    assert host._lit_role_combo.isHidden()
    assert host._lit_auto_size_ratio_spin.minimum() == 5
    assert host._lit_auto_size_ratio_spin.maximum() == 300


def test_effects_volume_builder_is_independent_and_compact(qapp) -> None:
    host = _Host()
    section = EffectsPropertyPageBuilder(host).make_volume_section()

    assert section.header.text() == "音量柱"
    assert section.header_switch is host._volume_enabled_switch
    assert list(section.groups) == ["样式", "颜色", "大小与位置", "时间", "闪烁"]
    assert host._volume_column_count_spin.maximum() == 16
    assert host._volume_fill_btn.objectName() == "volume_fill_color"
    # 颜色来源三档，以及借用角色颜色时才显示的角色下拉。
    volume_appearance_data = [
        host._volume_appearance_mode_combo.itemData(index)
        for index in range(host._volume_appearance_mode_combo.count())
    ]
    assert volume_appearance_data == ["custom", "auto", "role"]
    assert host._volume_role_combo.isHidden()


def test_effects_role_source_combos_route_to_style_fields(qapp) -> None:
    host = _Host()
    builder = EffectsPropertyPageBuilder(host)
    _volume = builder.make_volume_section()
    _lit = builder.make_lit_section()

    # 下拉条目由宿主按方案表重建（_refresh_role_source_combo，重建期间
    # blockSignals）；这里同样屏蔽填充信号，builder 契约只验证字段路由。
    host._volume_role_combo.blockSignals(True)
    host._lit_role_combo.blockSignals(True)
    host._volume_role_combo.addItem("全局默认", "__global__")
    host._volume_role_combo.addItem("青", "青")
    host._lit_role_combo.addItem("全局默认", "__global__")
    host._lit_role_combo.addItem("标题", "标题")
    host._volume_role_combo.blockSignals(False)
    host._lit_role_combo.blockSignals(False)
    host._volume_role_combo.setCurrentIndex(1)
    host._lit_role_combo.setCurrentIndex(1)

    assert host.updates == [
        {"volume_role_name": "青"},
        {"lit_role_name": "标题"},
    ]


def test_effects_lit_builder_routes_transformed_values(qapp) -> None:
    host = _Host()
    builder = EffectsPropertyPageBuilder(host)
    _volume = builder.make_volume_section()
    _lit = builder.make_lit_section()

    host._volume_enabled_switch.setChecked(True)
    host._lit_enabled_switch.setChecked(True)
    host._volume_ratio_spin.setValue(3)
    host._volume_flash_duration_spin.setValue(25)
    host._lit_transition_mode_combo.setCurrentIndex(2)
    host._lit_shadow_check.setChecked(True)
    host._lit_appearance_mode_combo.setCurrentIndex(
        host._lit_appearance_mode_combo.findData("role")
    )
    host._lit_auto_size_ratio_spin.setValue(80)

    assert host.updates == [
        {"volume_enabled": True},
        {"lit_enabled": True, "lit_style": "circle"},
        {"volume_ratio": 3.0},
        {"volume_flash_duration_ratio": 0.25},
        {"lit_transition_mode": "slide"},
        # 切到滑动且距离为 0 时自动补默认位移（否则视觉上等于淡入淡出）。
        {"lit_transition_distance": 24},
        {"lit_shadow": True},
        {"lit_appearance_mode": "role"},
        {"lit_auto_size_ratio_pct": 80},
    ]


def test_core_effect_combos_hover_previews_render_and_hide_on_leave(
    qapp, monkeypatch, skia_clips
) -> None:
    """特效页全部 7 个核心视觉效果下拉框均支持悬停动态演示，且移出即收起。"""
    from PyQt6.QtCore import QPoint, Qt
    from krok_helper.subtitle_render.domain.models import Style
    from krok_helper.subtitle_render.domain.paint import (
        KaraokeColors,
        KaraokeColorState,
        PaintFill,
    )
    from krok_helper.subtitle_render.frontend.properties.controls import (
        animation_preview as ap,
        effect_preview as ep,
    )

    host = _Host()
    builder = EffectsPropertyPageBuilder(host)
    _animation = builder.make_animation_section()
    _lit = builder.make_lit_section()

    combos = [
        (host._karaoke_anim_combo, "karaoke_anim", ep.KARAOKE_ANIM_META, False),
        (host._reverse_karaoke_anim_combo, "reverse_karaoke_anim", ep.REVERSE_KARAOKE_ANIM_META, False),
        (host._scanline_shape_combo, "scanline_shape", ep.SCANLINE_SHAPE_META, False),
        (host._scanline_effect_combo, "scanline_effect", ep.SCANLINE_EFFECT_META, False),
        (host._fx_sing_combo, "sing_fx", ep.SING_FX_META, False),
        (host._lit_style_combo, "lit_style", ep.LIT_STYLE_META, True),
        (host._lit_transition_mode_combo, "lit_transition_mode", ep.LIT_TRANSITION_META, True),
    ]

    # Verify every single option across all 7 categories has metadata & renders distinct animated frames.
    sing_canvas = ep.SingingEffectPreviewCanvas()
    lit_canvas = ep.LitIndicatorPreviewCanvas()
    try:
        for combo, category, meta_table, is_lit in combos:
            assert isinstance(combo, ap.HoverPreviewComboBox)
            for idx in range(combo.count()):
                key = str(combo.itemData(idx))
                assert key in meta_table, f"Missing preview meta for {category}:{key}"
                if is_lit:
                    lit_canvas.set_effect(category, key, style=host._style)
                    lit_canvas.set_phase(0.02)
                    img_a = lit_canvas.grab().toImage()
                    lit_canvas.set_phase(0.36)
                    img_b = lit_canvas.grab().toImage()
                else:
                    sing_canvas.set_effect(category, key, style=host._style)
                    sing_canvas.set_phase(0.01)
                    img_a = sing_canvas.grab().toImage()
                    sing_canvas.set_phase(0.24)
                    img_b = sing_canvas.grab().toImage()
                assert not img_a.isNull() and not img_b.isNull()
                assert img_a != img_b, f"Static preview for {category}:{key}"
    finally:
        sing_canvas.deleteLater()
        lit_canvas.deleteLater()

    # Verify live menu hover, global default color scheme sync, inherit tracking & cursor-leave cleanup.
    host._karaoke_anim_combo.setCurrentIndex(host._karaoke_anim_combo.findData("zoom_pulse"))
    for combo, category, _meta_table, is_lit in combos:
        menu = combo.build_preview_menu()
        try:
            menu.show()
            qapp.processEvents()
            target_row = min(1, combo.count() - 1)
            row_center = menu._row_global_rect(target_row).center()
            monkeypatch.setattr(ap.QCursor, "pos", staticmethod(lambda pt=row_center: pt))
            pop = menu.preview_for_row(target_row, track_cursor=True)
            qapp.processEvents()
            assert pop is not None
            assert pop.parent() is None
            assert pop.isVisible()
            assert pop.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            assert pop.canvas.is_animating()
            assert pop.canvas.category == category
            assert pop.canvas.effect_key == str(combo.itemData(target_row))

            if category == "reverse_karaoke_anim":
                # Row 0 is "inherit" and should reflect current _karaoke_anim_combo ("zoom_pulse").
                row0_center = menu._row_global_rect(0).center()
                monkeypatch.setattr(ap.QCursor, "pos", staticmethod(lambda pt=row0_center: pt))
                menu.preview_for_row(0, track_cursor=True)
                assert pop.canvas._effective_karaoke_mode() == "zoom_pulse"

            if category == "karaoke_anim":
                pop.canvas.set_phase(0.26)
                before_img = skia_clips(pop.canvas)
                assert before_img is not None
                host._style = Style(
                    karaoke_colors=KaraokeColors(
                        before=KaraokeColorState(
                            text=PaintFill(mode="gradient_vertical", start_color="#FEF08A", end_color="#F472B6"),
                            stroke=PaintFill(color="#1E1B4B"),
                        ),
                        after=KaraokeColorState(
                            text=PaintFill(mode="gradient_vertical", start_color="#38BDF8", end_color="#22C55E"),
                            stroke=PaintFill(color="#0F172A"),
                        ),
                    ),
                    stroke_width_px=6,
                )
                menu.preview_for_row(target_row, track_cursor=True)
                pop.canvas.set_phase(0.26)
                qapp.processEvents()
                after_img = skia_clips(pop.canvas)
                assert after_img != before_img

            outside = QPoint(menu.x() - 220, menu.y() - 220)
            monkeypatch.setattr(ap.QCursor, "pos", staticmethod(lambda pt=outside: pt))
            menu._sync_preview_with_cursor()
            qapp.processEvents()
            assert not pop.isVisible()
            assert not pop.canvas.is_animating()
            assert not menu._preview_cursor_timer.isActive()
        finally:
            menu.close()
            menu.deleteLater()
            qapp.processEvents()


def test_stroke_flash_strength_roundtrip_and_control(qapp):
    """旧样式保留原亮度，面板数值可保存并在读回时钳制。"""
    from krok_helper.subtitle_render.domain.models import style_from_dict, style_to_dict

    assert style_from_dict({}).stroke_flash_strength_pct == 100
    for raw, expected in ((-10, 0), (35, 35), (120, 100)):
        look = style_from_dict({"stroke_flash_strength_pct": raw})
        assert style_to_dict(look)["stroke_flash_strength_pct"] == expected
    host = _Host()
    _section = EffectsPropertyPageBuilder(host).make_animation_section()
    host._stroke_flash_check.setChecked(True)
    host._stroke_flash_strength.setValue(35)
    assert {"stroke_flash_strength_pct": 35} in host.updates
    host._stroke_flash_check.setChecked(False)


def test_stroke_flash_checkbox_hover_preview_and_tooltip_suppression(qapp) -> None:
    """唱字闪光开关悬停时弹出走字闪白演示卡片，并屏蔽重复文本 tooltip。"""
    from PyQt6.QtCore import QEvent, Qt
    from krok_helper.subtitle_render.frontend.properties.controls import (
        animation_preview as ap,
        effect_preview as ep,
    )

    host = _Host()
    _entry = EffectsPropertyPageBuilder(host).make_animation_section()
    section = host._sing_section
    try:
        section.show()
        qapp.processEvents()

        assert host._stroke_flash_check.isVisible()
        hover_filter = host._stroke_flash_hover_filter
        assert isinstance(hover_filter, ap.WidgetPreviewHoverFilter)

        # Native tooltip event is absorbed so it never doubles up behind the animated card.
        tooltip_event = QEvent(QEvent.Type.ToolTip)
        assert hover_filter.eventFilter(host._stroke_flash_check, tooltip_event) is True

        hover_filter.show_popover()
        qapp.processEvents()
        pop = hover_filter.popover()
        assert pop is not None
        assert pop.parent() is None
        assert pop.isVisible()
        assert pop.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert isinstance(pop.canvas, ep.SingingEffectPreviewCanvas)
        assert pop.canvas.category == "stroke_flash"
        assert pop.canvas.is_animating()

        # Compare pre-sing idle frame vs flash-hit frame right after char 0 start.
        pop.canvas.set_phase(0.01)
        idle_img = pop.canvas.grab().toImage()
        pop.canvas.set_phase(0.05)  # ~320 ms (100 ms into char 0 -> active white stroke flash)
        flash_img = pop.canvas.grab().toImage()
        assert idle_img != flash_img

        hover_filter.hide_popover()
        qapp.processEvents()
        assert not pop.isVisible()
        assert not pop.canvas.is_animating()
    finally:
        section.close()
        section.deleteLater()
        qapp.processEvents()


def test_effects_wipe_feather_and_scanline_blend_mode_controls(qapp) -> None:
    from krok_helper.subtitle_render.domain.models import (
        Style,
        style_from_dict,
        style_to_dict,
        style_with_output_scanline,
    )
    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    host = _Host()
    _section = EffectsPropertyPageBuilder(host).make_animation_section()
    assert isinstance(host._wipe_feather_control, CanvasSliderSpinBox)
    assert host._scanline_blend_pill.currentRouteKey() == "normal"

    host._wipe_feather_control.setValue(24)
    assert host.updates[-1] == {"wipe_feather_px": 24}

    host._scanline_blend_pill.widget("screen").click()
    assert host.updates[-1] == {"scanline_blend_mode": "screen"}
    host._scanline_blend_pill.widget("add").click()
    assert host.updates[-1] == {"scanline_blend_mode": "add"}

    # Serialization + output-height scaling roundtrip.
    style = Style(wipe_feather_px=30, scanline_blend_mode="screen")
    restored = style_from_dict(style_to_dict(style))
    assert restored.wipe_feather_px == 30
    assert restored.scanline_blend_mode == "screen"
    assert style_with_output_scanline(style, 2160).wipe_feather_px == 60
    assert style_from_dict({"scanline_blend_mode": "invalid"}).scanline_blend_mode == "normal"

    panel = PropertyPanel()
    panel.set_style(Style(scanline_enabled=True, wipe_feather_px=18, scanline_blend_mode="add"))
    assert panel._wipe_feather_control.value() == 18
    assert panel._scanline_blend_pill.currentRouteKey() == "add"
    assert panel._scanline_blend_pill.isEnabled() is True
    panel.set_style(Style(scanline_enabled=False, scanline_blend_mode="screen"))
    assert panel._scanline_blend_pill.currentRouteKey() == "screen"
    assert panel._scanline_blend_pill.isEnabled() is False
    panel.close()
    panel.deleteLater()


def test_scanline_blend_pill_hover_preview_and_tooltip_suppression(qapp, skia_clips) -> None:
    """混合模式药丸三档悬停时弹出实时混合说明动画卡片，并屏蔽重复文本 tooltip。"""
    from PyQt6.QtCore import QEvent, Qt
    from krok_helper.subtitle_render.frontend.properties.controls import (
        effect_preview as ep,
    )

    host = _Host()
    section = EffectsPropertyPageBuilder(host).make_animation_section()
    scanline_section = host._scanline_section
    try:
        scanline_section.show()
        qapp.processEvents()

        hover_filter = host._scanline_blend_hover_filter
        assert isinstance(hover_filter, ep.SegmentedPreviewHoverFilter)

        # Native tooltips on both the pill container and each segment button are suppressed.
        for target in (host._scanline_blend_pill, *host._scanline_blend_pill.items.values()):
            tooltip_event = QEvent(QEvent.Type.ToolTip)
            assert hover_filter.eventFilter(target, tooltip_event) is True

        images = {}
        for mode in ("normal", "screen", "add"):
            hover_filter.show_popover(mode)
            qapp.processEvents()
            pop = hover_filter.popover()
            assert pop is not None
            assert pop.parent() is None
            assert pop.isVisible()
            assert pop.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            assert isinstance(pop.canvas, ep.SingingEffectPreviewCanvas)
            assert pop.canvas.category == "scanline_blend_mode"
            assert pop.canvas.effect_key == mode
            assert pop.canvas.is_animating()

            pop.canvas.set_phase(0.42)
            qapp.processEvents()
            images[mode] = skia_clips(pop.canvas)
            assert images[mode] is not None

        # Normal / Screen / Add must ask Skia for distinct previews.
        assert images["normal"] != images["screen"]
        assert images["normal"] != images["add"]
        assert images["screen"] != images["add"]

        hover_filter.hide_popover()
        qapp.processEvents()
        pop = hover_filter.popover()
        assert pop is not None
        assert not pop.isVisible()
        assert not pop.canvas.is_animating()
    finally:
        section.close()
        section.deleteLater()
        scanline_section.close()
        scanline_section.deleteLater()
        qapp.processEvents()


def test_post_filter_group_headers_and_hover_follow_the_catalog(qapp) -> None:
    """逐行检查真实菜单，标题不可选，增加标题后悬停仍显示对应滤镜的样片。"""
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from krok_helper.subtitle_render.domain.models import POST_FILTER_GROUPS, Style

    host = _Host()
    host._style = Style()
    section = EffectsPropertyPageBuilder(host).make_post_filter_section()
    host._post_filter_enabled_switch.setChecked(True)
    combo = host._post_filter_kind_combo
    menu = combo.build_preview_menu()
    try:
        section.show()
        menu.show()
        qapp.processEvents()
        row = 0
        for title, members in POST_FILTER_GROUPS:
            item = menu.view.item(row)
            assert menu.view.itemWidget(item).accessibleName() == title
            assert not (item.flags() & Qt.ItemFlag.ItemIsSelectable)
            assert menu.row_item_data(row) is None
            assert menu.preview_for_row(row) is None
            if row == 0:
                # 实际点击标题，检查界面既没有换滤镜，也没有提交样式修改。
                previous = combo.currentData(), host.updates.copy()
                QTest.mouseClick(
                    menu.view.viewport(), Qt.MouseButton.LeftButton,
                    pos=menu.view.visualItemRect(item).center(),
                )
                assert (combo.currentData(), host.updates) == previous
            row += 1
            for kind, label in members.items():
                assert menu.row_item_data(row) == kind
                assert combo.itemText(combo.findData(kind)) == label
                popover = menu.preview_for_row(row)
                assert popover is not None and popover.isVisible()
                assert popover.canvas.effect_key == kind
                row += 1
        assert menu.view.count() == row
        # 末行与原下标相差所有分组标题的数量，触发它应准确选中最后一项。
        menu.action_for_combo_index(combo.findData("ink_bleed")).trigger()
        assert combo.currentData() == "ink_bleed"
        assert host.updates[-1]["post_filters"][0].kind == "ink_bleed"
    finally:
        menu.close()
        menu.deleteLater()
        section.close()
        section.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("adding", [False, True], ids=["change", "add"])
@pytest.mark.parametrize("near_bottom", [False, True], ids=["down", "up"])
def test_post_filter_menus_fit_and_scroll_like_animation_menus(qapp, monkeypatch, adding, near_bottom) -> None:
    from PyQt6.QtCore import QRect
    from qfluentwidgets.components.widgets import menu as fluent_menu
    from krok_helper.subtitle_render.frontend.properties.pages.post_filter_stack import PostFilterStackEditor

    editor = PostFilterStackEditor()
    editor.add_kind("bloom")
    anchor = editor.add_button if adding else editor.kind_combo
    menu = None
    try:
        editor.show()
        qapp.processEvents()
        pos = anchor.mapToGlobal(QPoint())
        # 固定可用空间，覆盖同一个入口靠近屏幕顶端和底端的情况。
        screen = QRect(pos.x() - 300, pos.y() - (700 if near_bottom else 80), 900, 800)
        monkeypatch.setattr(fluent_menu, "getCurrentScreenGeometry", lambda: screen)
        QTest.mouseClick(anchor, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        menu = qapp.activePopupWidget()
        assert menu is not None and menu.isVisible()
        view = menu.view
        assert view.maxVisibleItems() == 12
        assert view.viewport().height() // menu.itemHeight == 12
        assert view.verticalScrollBar().maximum() > 0
        assert screen.contains(menu.geometry())
        if near_bottom:
            assert menu.geometry().bottom() < pos.y() + anchor.height()
        else:
            assert menu.y() > pos.y()

        full = menu.geometry()
        tabs = menu.tab_strip
        tab_pos = tabs.mapToGlobal(QPoint())
        view.scrollToBottom()
        qapp.processEvents()
        assert view.viewport().rect().contains(view.visualItemRect(view.item(view.count() - 1)).center())
        assert tabs.mapToGlobal(QPoint()) == tab_pos
        QTest.mouseClick(tabs.buttons()["纹理与介质"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert tabs.mapToGlobal(QPoint()) == tab_pos
        assert view.verticalScrollBar().value() == 0
        if not near_bottom:
            assert menu.height() < full.height()
        QTest.mouseClick(tabs.buttons()["all"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert menu.geometry() == full
    finally:
        if menu is not None:
            menu.close()
        editor.close()
        editor.deleteLater()
        qapp.processEvents()


def test_post_filter_popup_tabs_filter_without_changing_the_selected_effect(qapp) -> None:
    """从按钮打开下拉框，逐个点击固定表头，再从筛选结果选中工程滤镜。"""
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from krok_helper.subtitle_render.domain.models import POST_FILTER_CATEGORY_TABS, POST_FILTER_GROUPS, Style

    host = _Host()
    host._style = Style()
    section = EffectsPropertyPageBuilder(host).make_post_filter_section()
    section.resize(370, 350)
    host._post_filter_enabled_switch.setChecked(True)
    combo = host._post_filter_kind_combo
    try:
        section.show()
        qapp.processEvents()
        QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
        menu = combo.dropMenu
        assert menu is not None and menu.isVisible()
        strip = menu.tab_strip
        assert strip.isVisible() and strip.geometry().bottom() < menu.view.viewport().geometry().top()
        buttons = strip.buttons()
        assert [button.text() for button in buttons.values()] == ["全部", "光学", "形变", "信号", "调色", "纹理"]
        assert buttons["all"].isChecked()
        selected_before = combo.currentData(), host.updates.copy()
        for title, members in POST_FILTER_GROUPS:
            button = buttons[title]
            assert button.accessibleName() == title
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            assert menu.isVisible() and button.isChecked()
            assert (combo.currentData(), host.updates) == selected_before
            rows = [i for i in range(menu.view.count()) if not menu.view.item(i).isHidden()]
            assert [menu.row_item_data(i) for i in rows] == list(members)
        QTest.mouseClick(buttons["all"], Qt.MouseButton.LeftButton)
        assert all(not menu.view.item(row).isHidden() for row in range(menu.view.count()))
        assert menu.view.count() == len(POST_FILTER_GROUPS) + combo.count()
        assert [buttons[title].text() for title, _ in POST_FILTER_GROUPS] == [
            label for _, label in POST_FILTER_CATEGORY_TABS
        ]

        # 「纹理」的末行与组合框索引不同，点击实际列表行检查工程里仍选中油墨洇边。
        QTest.mouseClick(buttons["纹理与介质"], Qt.MouseButton.LeftButton)
        last = menu.view.item(menu.view.count() - 1)
        QTest.mouseClick(menu.view.viewport(), Qt.MouseButton.LeftButton,
                         pos=menu.view.visualItemRect(last).center())
        assert combo.currentData() == "ink_bleed"
        assert host.updates[-1]["post_filters"][0].kind == "ink_bleed"
    finally:
        if combo.dropMenu is not None:
            combo.dropMenu.close()
        section.close()
        section.deleteLater()
        # 覆盖快速点选后立即销毁宿主：原菜单淡入时长内不能再访问视口。
        QTest.qWait(300)


def test_post_filter_builder_routes_controls_and_hover_previews(qapp, skia_clips) -> None:
    """画面后期设置路由 5 个模型字段，并带实时悬停说明动画预览。"""
    from krok_helper.subtitle_render.domain.models import (
        POST_FILTER_LABELS,
        Style,
        style_from_dict,
        style_to_dict,
    )
    from krok_helper.subtitle_render.frontend.properties.controls import (
        effect_preview as ep,
    )
    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    host = _Host()
    section = EffectsPropertyPageBuilder(host).make_post_filter_section()
    try:
        section.show()
        qapp.processEvents()
        assert section.header.text() == "画面后期"
        assert host._post_filter_enabled_switch.isChecked() is False
        combo = host._post_filter_kind_combo
        assert [combo.itemData(i) for i in range(combo.count())] == list(POST_FILTER_LABELS)
        assert host._post_filter_trigger_pill.currentRouteKey() == "always"
        assert host._post_filter_param_label.text() == "色散角度"

        host._post_filter_enabled_switch.setChecked(True)
        # 列表为空时打开总开关，会先放入一个默认滤镜。
        assert host.updates[-1] == {"post_filter_enabled": True, "post_filters": (PostFilterEntry(),)}

        combo.setCurrentIndex(combo.findData("wave"))
        assert host.updates[-1]["post_filters"][0].kind == "wave"
        assert host._post_filter_param_label.text() == "波动频率"

        host._post_filter_trigger_pill.widget("singing").click()
        assert host.updates[-1]["post_filters"][0].trigger == "singing"

        host._post_filter_strength_control.setValue(75)
        assert host.updates[-1]["post_filters"][0].strength_pct == 75

        host._post_filter_param_control.setValue(35)
        assert host.updates[-1]["post_filters"][0].param_pct == 35

        # 新滤镜要有自己可辨认的菜单样片，避免下拉框已接线却回落成普通辉光。
        assert isinstance(host._post_filter_kind_combo, ep.HoverPreviewComboBox)
        canvas = ep.SingingEffectPreviewCanvas("post_filter", "chromatic")
        previews = {}
        try:
            for key in POST_FILTER_LABELS:
                assert key in ep.POST_FILTER_META
                canvas.set_effect("post_filter", key, style=filter_style(post_filter_strength_pct=85))
                canvas.set_phase(0.45)
                qapp.processEvents()
                previews[key] = skia_clips(canvas)
                assert previews[key] is not None
        finally:
            canvas.close()
            canvas.deleteLater()
        assert previews["chromatic"] != previews["wave"]
        assert previews["wave"] != previews["glitch"]
        assert previews["glitch"] != previews["bloom"]
        assert previews["bloom"] != previews["starburst"]
        assert previews["directional_blur"] != previews["starburst"]

        # Serialization & clamping roundtrip.
        restored = style_from_dict(
            style_to_dict(
                filter_style(
                    post_filter_enabled=True,
                    post_filter_kind="bloom",
                    post_filter_trigger="transition",
                    post_filter_strength_pct=88,
                    post_filter_param_pct=20,
                )
            )
        )
        assert restored.post_filter_enabled is True
        assert first_filter(restored).kind == "bloom"
        assert first_filter(restored).trigger == "transition"
        assert first_filter(restored).strength_pct == 88
        assert first_filter(restored).param_pct == 20
        # 未知滤镜不悄悄换成别的效果：关闭总开关、不留滤镜。
        bogus = style_from_dict({"post_filter_kind": "bogus", "post_filter_enabled": True})
        assert (bogus.post_filter_enabled, bogus.post_filters) == (False, ())
        assert first_filter(style_from_dict({"post_filter_kind": "wave", "post_filter_trigger": "bogus"})).trigger == "always"
        assert first_filter(style_from_dict({"post_filter_kind": "wave", "post_filter_strength_pct": 999})).strength_pct == 100

        panel = PropertyPanel()
        panel.set_style(
            filter_style(
                post_filter_enabled=True,
                post_filter_kind="glitch",
                post_filter_trigger="singing",
                post_filter_strength_pct=65,
                post_filter_param_pct=80,
            )
        )
        assert panel._post_filter_enabled_switch.isChecked() is True
        assert panel._post_filter_kind_combo.currentData() == "glitch"
        assert panel._post_filter_trigger_pill.currentRouteKey() == "singing"
        assert panel._post_filter_strength_control.value() == 65
        assert panel._post_filter_param_control.value() == 80
        assert panel._post_filter_param_label.text() == "闪烁节奏"
        panel.close()
        panel.deleteLater()
    finally:
        section.close()
        section.deleteLater()
        qapp.processEvents()


def test_effect_family_fields_restore_and_edit_each_legacy_id_independently(qapp) -> None:
    """工程回填六处原有效果；编辑某个变体只写回所属字段。"""
    from krok_helper.subtitle_render.domain.models import Style, style_to_dict
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel

    panel = PropertyPanel()
    changes = []
    panel.styleChanged.connect(changes.append)
    try:
        bindings = (
            ("entry_anim", panel._entry_anim_combo, "snow_solid", "feather"),
            ("exit_anim", panel._exit_anim_combo, "rise", "slide_out"),
            ("section_head_anim", panel._section_head_anim_combo, "heart", "note"),
            ("section_tail_anim", panel._section_tail_anim_combo, "snow", "petal"),
            ("sing_fx", panel._fx_sing_combo, "twinkle_classic", "twinkle"),
            ("scanline_effect", panel._scanline_effect_combo, "snow_solid", "snow"),
        )
        persisted = {key: old for key, _, old, _ in bindings}
        panel.set_style(Style(section_edge_anim_enabled=True, scanline_enabled=True, **persisted), emit=False)
        assert not changes
        for _, main, old, _ in bindings:
            assert main.variant_field.has_choices()
            assert main.currentData() == main.variant_field.combo.currentData() == old
        assert panel._entry_anim_combo.currentText() == "飘舞 · 雪花（实心）"

        for key, main, _, new in bindings:
            variants = main.variant_field.combo
            variants.setCurrentIndex(variants.findData(new))
            persisted[key] = new
            saved = style_to_dict(panel.subtitle_style)
            assert main.currentData() == new
            assert {field: saved[field] for field in persisted} == persisted
        assert len(changes) == len(bindings)

        # 只禁用本身的栏目时保留当前变体，全局控件仍可操作。
        panel._section_edge_check.setChecked(False)
        panel._scanline_enabled_switch.setChecked(False)
        for main in (panel._section_head_anim_combo, panel._section_tail_anim_combo, panel._scanline_effect_combo):
            assert not main.variant_field.combo.isEnabled()
            assert main.variant_field.combo.currentData() == main.currentData()
        assert panel._entry_anim_combo.variant_field.combo.isEnabled()
    finally:
        panel.close()
        panel.deleteLater()
        qapp.processEvents()


def test_turbulence_preset_switch_in_property_panel(qapp) -> None:
    """检查工程回填、预设切换及滤镜来回切换时的控件和模型值。"""
    from krok_helper.subtitle_render.domain.models import Style
    from krok_helper.subtitle_render.frontend.properties.property_panel import PropertyPanel

    panel = PropertyPanel()
    try:
        panel.set_style(filter_style(post_filter_enabled=True, post_filter_kind="turbulence",
                              post_filter_turbulence_preset="heat_haze", post_filter_trigger="singing",
                              post_filter_strength_pct=25, post_filter_param_pct=50))
        kinds = panel._post_filter_kind_combo
        presets = panel._post_filter_turbulence_preset_combo
        field = panel._post_filter_turbulence_preset_field
        assert kinds.findData("heat_haze") == -1
        assert [presets.itemText(i) for i in range(presets.count())] == ["标准湍流", "热浪扰动"]
        assert presets.currentData() == "heat_haze" and not field.isHidden()
        assert panel._post_filter_param_label.text() == "扰动范围"
        presets.setCurrentIndex(presets.findData("standard"))
        assert first_filter(panel.subtitle_style).turbulence_preset == "standard"
        presets.setCurrentIndex(presets.findData("heat_haze"))
        kinds.setCurrentIndex(kinds.findData("wave"))
        assert field.isHidden()
        kinds.setCurrentIndex(kinds.findData("turbulence"))
        assert presets.currentData() == "heat_haze" and not field.isHidden()
        assert first_filter(panel.subtitle_style).strength_pct == 25
        assert first_filter(panel.subtitle_style).param_pct == 50
        assert first_filter(panel.subtitle_style).trigger == "singing"
    finally:
        panel.close()
        panel.deleteLater()
        qapp.processEvents()


def test_filter_rows_and_category_tabs_follow_theme_without_editing(qtbot):
    from PyQt6.QtGui import QColor
    from krok_helper.subtitle_render.frontend.properties.controls.menu_category_tabs import _CategoryTabButton
    from krok_helper.subtitle_render.frontend.properties.pages.post_filter_stack import PostFilterStackEditor
    from krok_helper.theme_workbench import ThemeMode, palette, theme

    def has_ink(widget, color):
        image = widget.grab().toImage()
        ink = QColor(color).lightness()
        # Skip the rounded edges and allow for antialiasing on the 14px grip.
        for y in range(image.height() // 4, 3 * image.height() // 4):
            for x in range(image.width() // 4, 3 * image.width() // 4):
                pixel = image.pixelColor(x, y)
                if pixel.alpha() > 128 and abs(pixel.lightness() - ink) < 64:
                    return True
        return False

    editor = PostFilterStackEditor()
    qtbot.addWidget(editor)
    editor.add_kind("bloom")
    editor.add_kind("line_boil")
    editor._rows[0].enabled_box.click()
    editor.show()
    tab = _CategoryTabButton("all", "全部", editor)
    tab.resize(80, 25)
    tab.setChecked(True)
    tab.show()
    edits = []
    editor.filtersChanged.connect(edits.append)
    original = theme.mode
    try:
        for mode in (ThemeMode.LIGHT, ThemeMode.DARK, ThemeMode.LIGHT):
            theme.mode = mode
            p = palette()
            qtbot.waitUntil(lambda: editor._pin_note.palette().windowText().color() == QColor(p.text_secondary))
            for row, color in zip(editor._rows, (p.text_disabled, p.text_secondary), strict=True):
                assert row.summary_label.palette().windowText().color() == QColor(color)
                assert has_ink(row.handle, "white" if p.is_dark else "black")
            assert has_ink(tab, p.on_accent)
        assert not edits
    finally:
        theme.mode = original


def test_post_filter_stack_adds_reorders_and_edits_the_selected_filter(qapp) -> None:
    """列表按建议位置添加、拖动排序、移除；参数区只改选中的滤镜，换类型保留强度与触发时机。"""
    from krok_helper.subtitle_render.domain.timing import POST_FILTER_LABELS
    from krok_helper.subtitle_render.frontend.properties.pages.post_filter_stack import PostFilterStackEditor

    editor = PostFilterStackEditor()
    emitted = []
    editor.filtersChanged.connect(emitted.append)
    try:
        editor.show()
        assert not editor.details.isVisible() and editor.add_button.isEnabled()
        for kind in ("bloom", "wave", "line_boil"):
            editor.add_kind(kind)
        kinds = lambda: [entry.kind for entry in editor.filters()]  # noqa: E731
        assert kinds() == ["line_boil", "wave", "bloom"] and editor.selected_kind() == "line_boil"
        assert emitted[-1] == editor.filters()
        qapp.processEvents()

        # 选中柔焦后改强度和触发时机，只有它变化。
        editor.select_kind("bloom")
        editor.strength_control.setValue(81)
        editor.trigger_pill.widget("singing").click()
        assert [(e.kind, e.strength_pct, e.trigger) for e in editor.filters()] == [
            ("line_boil", 50, "always"), ("wave", 50, "always"), ("bloom", 81, "singing")]
        # 已在列表中的类型不可再选；换类型时保留强度与触发时机。
        combo = editor.kind_combo
        assert not combo.items[combo.findData("wave")].isEnabled
        combo.setCurrentIndex(combo.findData("glitch"))
        assert editor.filters()[2] == replace(editor.filters()[2], kind="glitch", strength_pct=81, trigger="singing")

        # 把信号故障拖到波纹前面；手绘跳线固定在最前，没有拖动柄。
        rows = {row.kind: row for row in editor._rows}
        target = rows["wave"]
        editor._drag_to("glitch", target.mapToGlobal(target.rect().topLeft()))
        editor._drop("glitch")
        assert kinds() == ["line_boil", "glitch", "wave"]
        assert rows["line_boil"].handle.cursor().shape() != Qt.CursorShape.SizeVerCursor

        # 停用保留参数，原先的四项上限不再阻止添加。
        editor._set_entry_enabled("wave", False)
        assert not editor.filters()[2].enabled
        editor.add_kind("chromatic")
        assert len(editor.filters()) == 4 and editor.add_button.isEnabled()
        # 色散插在第一个处理位置比它靠后的滤镜（信号故障）之前。
        assert kinds() == ["line_boil", "chromatic", "glitch", "wave"]
        editor._remove_entry("glitch")
        assert kinds() == ["line_boil", "chromatic", "wave"] and editor.add_button.isEnabled()
        # 宿主回填不会发出修改信号，并保留当前选中项。
        count = len(emitted)
        editor.select_kind("wave")
        editor.set_filters(editor.filters())
        assert len(emitted) == count and editor.selected_kind() == "wave"
        editor.add_kind("glitch")
        editor.add_kind("bloom")
        assert len(editor.filters()) == 5 and editor._performance_note.isHidden()
        editor._set_entry_enabled("wave", True)
        assert editor._performance_note.isVisible() and editor.add_button.isEnabled()
        editor.strength_control.setValue(0)
        assert editor._performance_note.isHidden()
        for kind in POST_FILTER_LABELS:
            editor.add_kind(kind)
        assert len(editor.filters()) == len(POST_FILTER_LABELS)
        assert not editor.add_button.isEnabled()
        editor._remove_entry("wave")
        assert editor.add_button.isEnabled()
    finally:
        editor.close()
        editor.deleteLater()
        qapp.processEvents()


def test_menu_category_tabs_widen_the_menu_for_long_labels(qapp) -> None:
    """分类按钮均分菜单宽度；最长的分类名（如日文的「テクスチャ」）须完整显示，不被省略。"""
    from PyQt6.QtWidgets import QListWidget
    from krok_helper.subtitle_render.frontend.properties.controls.menu_category_tabs import MenuCategoryTabs

    view = QListWidget()
    try:
        tabs = MenuCategoryTabs((("a", "光学", "光学"), ("b", "Distortion effects", "Distortion effects")), view)
        assert tabs.minimum_menu_width() > MenuCategoryTabs.MIN_MENU_WIDTH
        view.resize(tabs.minimum_menu_width(), 300)
        view.show()
        qapp.processEvents()
        assert all(btn.width() >= btn.label_width() for btn in tabs.buttons().values())
        other = QListWidget()
        short = MenuCategoryTabs((("a", "光学", "光学"),), other)
        assert short.minimum_menu_width() == MenuCategoryTabs.MIN_MENU_WIDTH
        other.deleteLater()
    finally:
        view.close()
        view.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("grab", ["handle", "groove"])
def test_slider_writes_once_when_the_drag_ends(qapp, grab):
    """Window-level events: the round handle grabs its presses like a real mouse."""
    control = CanvasSliderSpinBox(timing_spin(0, 100))
    control.set_slider_range(0, 100)
    control.resize(400, control.height())
    control.show()
    qapp.processEvents()
    slider, window = control._slider, control.windowHandle()
    writes, ends = [], []
    control.valueChanged.connect(writes.append)
    slider.sliderReleased.connect(lambda: ends.append(slider.isSliderDown()))
    start = slider.handle.geometry().center() if grab == "handle" else QPoint(slider.width() // 4, 11)
    QTest.mousePress(window, Qt.MouseButton.LeftButton, pos=slider.mapTo(control, start))
    for part in (3, 2):
        QTest.mouseMove(window, slider.mapTo(control, QPoint(slider.width() // part, 11)))
        assert control.value() == slider.value() > 0  # The number follows the drag.
    assert writes == [] and slider.isSliderDown()
    QTest.mouseRelease(window, Qt.MouseButton.LeftButton,
                       pos=slider.mapTo(control, QPoint(slider.width() // 2, 11)))
    assert writes == [slider.value()] and not slider.isSliderDown()
    assert ends and not any(ends)
    slider.setValue(slider.value() + 1)  # Keys have no release, so they still write at once.
    assert writes[1:] == [slider.value()]
    control.close()


def test_clicking_the_handle_keeps_a_number_beyond_the_slider(qapp):
    control = CanvasSliderSpinBox(timing_spin(-8000, 8000))
    control.set_slider_range(-2000, 2000)
    control.resize(400, control.height())
    control.show()
    control.setValue(5000)
    qapp.processEvents()
    slider, window = control._slider, control.windowHandle()
    writes = []
    control.valueChanged.connect(writes.append)
    end = slider.handle.geometry().center()

    def gesture(*points):
        QTest.mousePress(window, Qt.MouseButton.LeftButton, pos=slider.mapTo(control, end))
        for point in points:
            QTest.mouseMove(window, slider.mapTo(control, point))
        QTest.mouseRelease(window, Qt.MouseButton.LeftButton,
                           pos=slider.mapTo(control, points[-1] if points else end))

    gesture()
    gesture(end + QPoint(3, 0))  # Past the end, so the handle has not moved.
    assert writes == [] and control.value() == 5000
    gesture(QPoint(slider.width() // 2, 11), end + QPoint(3, 0))
    assert writes == [2000] and control.value() == 2000  # Dragged away and back to the end.
    control.setValue(-8000)
    writes.clear()
    end = slider.handle.geometry().center()
    gesture()
    assert writes == [] and control.value() == -8000
    control.close()
