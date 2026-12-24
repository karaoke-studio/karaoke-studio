"""前黑/后黑属性页构建与信号测试。"""

from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import QPoint, Qt, QTranslator
from PyQt6.QtWidgets import QApplication

from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.roll import (
    ROLL_FILL_TILE,
    ROLL_MAIN_TRANSITION_CROSSFADE,
    RollSegmentConfig,
    build_roll_timeline,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _panel(qapp):
    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    return PropertyPanel()


def test_rolls_source_duration_hint_without_touching_duration(qapp):
    panel = _panel(qapp)
    pre = RollSegmentConfig(
        enabled=True,
        source=BackgroundSource(kind="video", path="D:/intro.mp4"),
        source_duration_ms=65_500,
        duration_ms=3000,
    )
    panel.set_rolls_state(pre, None)
    hint = panel._roll_duration_hints["pre"]["video"]
    assert not hint.isHidden()
    assert hint.text() == "【素材时长： 00:01:05.500（65.500秒）】"
    # 用户填写的持续时长保持不变。
    assert panel._roll_duration_spins["pre"].value() == 3.0
    # 静态图片/纯色无固有时长 → 不显示提示。
    panel.set_rolls_state(
        RollSegmentConfig(
            enabled=True,
            source=BackgroundSource(kind="image", path="D:/pic.png"),
            source_duration_ms=0,
        ),
        None,
    )
    assert panel._roll_duration_hints["pre"]["image"].isHidden()
    assert panel._roll_duration_hints["pre"]["image"].text() == ""


def test_roll_editor_separates_selection_and_activation_and_uses_exact_source_length(qapp):
    panel = _panel(qapp)
    post = RollSegmentConfig(
        source=BackgroundSource(kind="image_sequence", path="D:/frame_%03d.png", source_fps=23.976),
        source_duration_ms=6522,
        audio_path="D:/片尾.wav",
    )
    panel.set_rolls_state(None, post)
    board = panel._rolls_page_builder
    changes = []
    panel.rollConfigChanged.connect(lambda *args: changes.append(args))
    board.tiles["post"].area.click()
    assert not changes
    assert not board.tiles["post"].toggle.isChecked()
    assert panel._roll_fill_combos["pre"].isHidden()
    assert not panel._roll_fill_combos["post"].isHidden()
    assert not board.remove_audio["post"].isHidden()
    assert "23.976" in board.fps["post"].text()
    board.tiles["pre"].toggle.click()
    assert board.selected == "post"
    assert changes == [("pre", {"enabled": True})]
    assert panel._roll_duration_spins["post"].value() == 3
    board.full_length["post"].click()
    assert changes[-1] == ("post", {"duration_ms": 6522})
    panel.set_rolls_state(None, RollSegmentConfig(duration_ms=6522))
    assert panel._roll_duration_spins["post"].value() == 6.522
    assert board.remove_audio["post"].isHidden()
    assert board.full_length["post"].isHidden()


def test_roll_overview_reflows_and_retranslates_without_writing(qapp, monkeypatch):
    from krok_helper import localization
    from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index
    from krok_helper.subtitle_render.frontend.properties.property_panel import retranslate_properties

    panel = _panel(qapp)
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    index = property_page_index("rolls")
    panel.setCurrentIndex(index)
    panel.show()
    board = panel._rolls_page_builder
    changes = []
    panel.rollConfigChanged.connect(lambda *args: changes.append(args))
    pre = RollSegmentConfig(enabled=True, source=BackgroundSource(kind="image", path="D:/纯色.png"))
    panel.set_rolls_state(pre, None)
    duration = panel._roll_duration_spins["pre"]
    duration.lineEdit().setText("4.567 s")
    try:
        for language, expected, width in (("en_US", "Pre-roll", 480), ("ja_JP", "前黒", 320),
                                           ("zh_CN", "前黑", 760)):
            translator = None
            if language != "zh_CN":
                translator = QTranslator()
                assert translator.load(str(localization._CATALOG_DIR / f"workbench.{language}.qm"))
            monkeypatch.setattr(localization, "_catalog", translator)
            retranslate_properties(panel)
            panel.resize(width, 600)
            for _ in range(5):
                qapp.processEvents()
            assert board.tiles["pre"].title.text() == expected
            path = panel._roll_path_edits["pre"]["image"]
            assert path.text() == "纯色.png" and path.toolTip() == "D:/纯色.png"
            assert panel._roll_kind_combos["pre"].currentData() == "image"
            assert duration.lineEdit().text() == "4.567 s" and duration.value() == 3
            assert panel.widget(index).horizontalScrollBar().maximum() == 0
            spin = panel._roll_main_transition_spins["pre"]
            play = board.preview["pre", "main"]
            assert spin.mapTo(panel, QPoint()).x() + spin.width() <= play.mapTo(panel, QPoint()).x()
            assert play.mapTo(panel, QPoint()).x() + play.width() <= panel.width()
        assert not changes
        panel.set_rolls_state(RollSegmentConfig(enabled=True, duration_ms=0), None)
        assert board.tiles["pre"].duration.text() == "未生效"
        assert not board.preview["pre", "main"].isEnabled()
    finally:
        panel.close()


def test_roll_preview_loops_scrubs_and_releases_the_shared_transport(qapp):
    from krok_helper.subtitle_render.frontend.preview.roll_audition import RollAudition
    from krok_helper.subtitle_render.frontend.preview.transport_bar import TransportBar
    from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index
    from krok_helper.subtitle_render.frontend.properties.pages.rolls import RollContext

    panel = _panel(qapp)
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    transport = TransportBar(panel)
    transport.hide()
    player = RollAudition(transport, panel)
    pre = RollSegmentConfig(enabled=True)
    post = RollSegmentConfig(enabled=True, duration_ms=2000)
    plan = build_roll_timeline(pre, post, track_end_ms=222000)
    transport.set_roll_plan(plan)
    transport.set_duration(plan.total_ms)
    transport.set_time(9500)
    panel.set_roll_context(lambda: RollContext(plan, BackgroundSource(), first_lyric_ms=12000), player)
    panel.rollPreviewRequested.connect(lambda *key: player.start(plan, *key))
    panel.set_rolls_state(pre, post)
    panel.setCurrentIndex(property_page_index("rolls"))
    panel.show()
    qapp.processEvents()
    board = panel._rolls_page_builder
    try:
        assert "03:47.000" in board.summary.text()
        assert "00:12.000 → 00:15.000" in board.status["pre"].text()
        board.preview["pre", "main"].click()
        assert player.key == ("pre", "main") and transport.is_playing()
        bar = board.bars["pre"]
        assert "00:02.700 – 00:03.000" in bar.interval.text()
        transport._set_slider_silently(player.end_ms)
        qapp.processEvents()
        assert player.start_ms <= transport.current_time_ms < player.end_ms
        bar.play.click()
        bar.scrub.setValue(2888)
        assert not transport.is_playing() and transport.current_time_ms == 2888
        player.refresh(plan)
        assert not transport.is_playing() and transport.current_time_ms == 2888
        board.tiles["post"].area.click()
        assert player.key is None and transport.current_time_ms == 9500
        board.preview["post", "self"].click()
        board.bars["post"].loop.setChecked(False)
        transport._set_slider_silently(plan.total_ms)
        transport.pause()
        qapp.processEvents()
        assert transport.current_time_ms == plan.total_ms - 1
        assert not transport.is_playing()
        panel.setCurrentIndex(property_page_index("background"))
        assert player.key is None and transport.current_time_ms == 9500
    finally:
        panel.close()


def test_roll_defaults_dialog_round_trips_values(qapp):
    from krok_helper.subtitle_render.frontend.dialogs.roll_defaults import (
        RollDefaultsDialog,
    )

    dialog = RollDefaultsDialog(
        {
            "duration_ms": 4201,
            "fill": "tile",
            "main_transition_style": "crossfade",
            "main_transition_ms": 500,
            "self_transition_style": "white",
            "self_transition_ms": 200,
            "auto_offset_subtitles": False,
        }
    )
    try:
        values = dialog.selection()
        assert values["duration_ms"] == 4201
        assert values["fill"] == "tile"
        assert values["main_transition_style"] == "crossfade"
        assert values["main_transition_ms"] == 500
        assert values["self_transition_style"] == "white"
        assert values["self_transition_ms"] == 200
        assert values["auto_offset_subtitles"] is False
    finally:
        dialog.deleteLater()


def test_roll_solid_color_button_refreshes_and_screen_pick_applies(qapp):
    from PyQt6.QtGui import QColor

    panel = _panel(qapp)
    pre = RollSegmentConfig(
        enabled=True,
        source=BackgroundSource(kind="solid", color="#112233"),
    )
    panel.set_rolls_state(pre, None)
    button = panel._roll_solid_buttons["pre"]
    assert button.color == "#112233"

    # 配色对话框/取色器最终都走 rollConfigChanged；面板回填必须刷新色块。
    panel.set_rolls_state(
        RollSegmentConfig(
            enabled=True,
            source=BackgroundSource(kind="solid", color="#445566"),
        ),
        None,
    )
    assert button.color == "#445566"

    captured: dict[str, object] = {}
    panel._begin_screen_color_pick = lambda target, callback: captured.update(
        button=target, callback=callback
    )
    emitted: list[tuple[str, dict]] = []
    panel.rollConfigChanged.connect(
        lambda segment, changes: emitted.append((segment, changes))
    )
    button.screenPickRequested.emit()
    assert captured["button"] is button
    callback = captured["callback"]
    callback(QColor("#778899"))
    assert emitted == [("pre", {"solid_color": "#778899"})]


def test_rolls_page_defaults_match_product_spec(qapp):
    panel = _panel(qapp)
    assert panel._roll_duration_spins["pre"].value() == 3.0
    assert panel._roll_duration_spins["post"].value() == 3.0
    assert panel._roll_main_transition_spins["pre"].value() == 300
    assert panel._roll_main_transition_spins["post"].value() == 300
    assert panel._roll_self_transition_spins["pre"].value() == 300
    assert panel._roll_self_transition_spins["post"].value() == 300
    assert panel._roll_fill_combos["pre"].currentData() == "fit"
    assert panel._roll_main_transition_combos["pre"].currentData() == "crossfade"
    assert panel._roll_main_transition_combos["post"].currentData() == "crossfade"


def test_rolls_page_registered_in_navigation(qapp):
    panel = _panel(qapp)
    assert ("rolls", "前黑/后黑") in panel._PAGE_SPECS


def test_roll_transition_none_option_disables_duration(qapp):
    panel = _panel(qapp)
    main_combo = panel._roll_main_transition_combos["pre"]
    main_index = main_combo.findData("none")
    assert main_index >= 0
    assert main_combo.itemText(main_index) == "无"
    main_combo.setCurrentIndex(main_index)
    assert not panel._roll_main_transition_spins["pre"].isEnabled()

    self_combo = panel._roll_self_transition_combos["pre"]
    self_index = self_combo.findData("none")
    assert self_index >= 0
    assert self_combo.itemText(self_index) == "无"
    self_combo.setCurrentIndex(self_index)
    assert not panel._roll_self_transition_spins["pre"].isEnabled()


def test_roll_config_change_signals(qapp):
    panel = _panel(qapp)
    emitted: list[tuple[str, dict]] = []
    panel.rollConfigChanged.connect(lambda key, changes: emitted.append((key, dict(changes))))
    panel._roll_duration_spins["pre"].setValue(2.5)
    assert emitted[-1] == ("pre", {"duration_ms": 2500})
    panel._roll_main_transition_spins["post"].setValue(400)
    assert emitted[-1] == ("post", {"main_transition_ms": 400})
    panel._roll_fill_combos["pre"].setCurrentIndex(1)  # 平铺
    assert emitted[-1] == ("pre", {"fill": "tile"})
    panel._on_roll_kind_pill_changed("pre", "solid")
    assert emitted[-1] == ("pre", {"source_kind": "solid"})
    # 总开关。
    panel._roll_enabled_switches["post"].setChecked(True)
    assert emitted[-1] == ("post", {"enabled": True})
    # 自动偏移开关只在前黑段存在。
    panel._roll_auto_offset_switch.setChecked(False)
    assert emitted[-1] == ("pre", {"auto_offset_subtitles": False})


def test_roll_browse_and_audio_signals(qapp):
    panel = _panel(qapp)
    browse: list[tuple[str, str]] = []
    audio: list[str] = []
    panel.rollBrowseRequested.connect(lambda key, kind: browse.append((key, kind)))
    panel.rollAudioBrowseRequested.connect(audio.append)
    panel.rollAudioClearRequested.connect(audio.append)
    panel._roll_path_edits["pre"]["video"].parentWidget()  # 控件已构建
    # 段内 kind 胶囊切换会发 source_kind。
    panel._on_roll_segment_pill_changed("post")
    assert panel._roll_segment_stack.currentIndex() == 1


def test_set_rolls_state_round_trip(qapp):
    panel = _panel(qapp)
    pre = RollSegmentConfig(
        enabled=True,
        source=BackgroundSource(kind="video", path="D:/intro.mp4"),
        source_has_audio=True,
        audio_path="D:/intro.wav",
        duration_ms=3000,
        fill=ROLL_FILL_TILE,
        main_transition_ms=500,
        main_transition_style=ROLL_MAIN_TRANSITION_CROSSFADE,
        self_transition_ms=200,
    )
    post = RollSegmentConfig(
        enabled=True,
        source=BackgroundSource(kind="solid", color="#305070"),
        duration_ms=1500,
    )
    emitted: list[tuple[str, dict]] = []
    panel.rollConfigChanged.connect(lambda key, changes: emitted.append((key, dict(changes))))
    panel.set_rolls_state(pre, post)
    assert emitted == []  # 程序回填不发信号
    assert panel._roll_duration_spins["pre"].value() == 3.0
    assert panel._roll_enabled_switches["post"].isChecked()
    assert panel._roll_fill_combos["pre"].currentData() == "tile"
    assert panel._roll_main_transition_spins["pre"].value() == 500
    assert panel._roll_main_transition_combos["pre"].currentData() == "crossfade"
    assert panel._roll_audio_edits["pre"].text() == "D:/intro.wav"
    assert panel._roll_auto_offset_switch.isChecked()


def test_set_rolls_state_none_disables_transition_durations(qapp):
    panel = _panel(qapp)
    pre = RollSegmentConfig(
        enabled=True,
        source=BackgroundSource(kind="solid", color="#112233"),
        main_transition_ms=500,
        main_transition_style="none",
        self_transition_ms=200,
        self_transition_style="none",
    )
    panel.set_rolls_state(pre, None)
    assert panel._roll_main_transition_combos["pre"].currentData() == "none"
    assert panel._roll_self_transition_combos["pre"].currentData() == "none"
    assert not panel._roll_main_transition_spins["pre"].isEnabled()
    assert not panel._roll_self_transition_spins["pre"].isEnabled()
