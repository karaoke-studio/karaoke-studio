"""标题「时间跟随」：一个标题与另一个标题同时入场、同时退场。

跟随者的显示范围、偏移、时长、淡入淡出与自定义时间段一律取自来源条目，
入场/退场效果仍各自选择；来源被删除时跟随者把生效时间固化回自身。
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    Style,
    TitleOverlay,
    TitleTimeWindow,
    style_from_dict,
    style_to_dict,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack  # noqa: E402
from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir  # noqa: E402
from krok_helper.subtitle_render.engine.style.title_semantics import (  # noqa: E402
    resolve_title_timing,
    title_show_specs,
)
from krok_helper.subtitle_render.frontend.properties.property_panel import (  # noqa: E402
    PropertyPanel,
)
from krok_helper.subtitle_render.settings.property_controllers import (  # noqa: E402
    TitleOverlaysController,
)


def _source() -> TitleOverlay:
    return TitleOverlay(
        name="介绍1",
        enabled=True,
        text_template="介绍1",
        show_mode="custom",
        custom_windows=[TitleTimeWindow(1_000, 5_000, 200, 400)],
        entry_effect="crystal_shatter",
    )


def _follower(name: str, **changes) -> TitleOverlay:
    return TitleOverlay(
        name=name,
        enabled=True,
        text_template=name,
        show_mode="head",
        head_offset_ms=0,
        duration_ms=9_000,
        **changes,
    )


def _style(*overlays: TitleOverlay) -> Style:
    return Style(title_overlays=list(overlays))


def _follow(style: Style, index: int, source_index: int | None) -> Style:
    return TitleOverlaysController().set_time_source(style, index, source_index)


def test_followers_take_every_timing_field_but_keep_their_effects() -> None:
    style = _style(_source(), _follower("介绍2"), _follower("介绍3"))
    style = _follow(style, 1, 0)
    style = _follow(style, 2, 0)
    source, second, third = style.title_overlays
    assert source.title_id and second.time_source_id == source.title_id
    assert third.time_source_id == source.title_id
    track = TimingTrack()
    expected = title_show_specs(source, track, duration_ms=60_000)
    for follower in (second, third):
        resolved = resolve_title_timing(style, follower)
        assert title_show_specs(resolved, track, duration_ms=60_000) == expected
        # 自身字段原样保留，入场效果不随来源。
        assert follower.show_mode == "head"
        assert resolved.entry_effect == "fade"


def test_render_ir_uses_the_source_windows() -> None:
    style = _follow(_style(_source(), _follower("介绍2")), 1, 0)
    payload = title_to_ir(
        TimingTrack(), style, duration_ms=60_000, overlay=style.title_overlays[1]
    )
    assert payload is not None
    assert payload["windows"] == [[1_000, 5_000, 200, 400]]


def test_source_edits_propagate_and_disabled_source_still_drives_timing() -> None:
    controller = TitleOverlaysController()
    style = _follow(_style(_source(), _follower("介绍2")), 1, 0)
    style = controller.update(
        style,
        0,
        {"enabled": False, "custom_windows": [TitleTimeWindow(2_000, 3_000, 0, 0)]},
    )
    resolved = resolve_title_timing(style, style.title_overlays[1])
    assert title_show_specs(resolved, TimingTrack(), duration_ms=60_000) == [
        (2_000, 3_000, 0, 0)
    ]


def test_chains_resolve_and_cycles_are_rejected() -> None:
    style = _style(_source(), _follower("介绍2"), _follower("介绍3"))
    style = _follow(style, 1, 0)
    style = _follow(style, 2, 1)
    source, _second, third = style.title_overlays
    assert resolve_title_timing(style, third).custom_windows == source.custom_windows
    # 介绍1 不能再跟随间接跟随自己的 介绍3。
    controller = TitleOverlaysController()
    assert controller.time_source_candidates(style, 0) == []
    assert _follow(style, 0, 2) == style


def test_unfollowing_freezes_the_synced_timing() -> None:
    style = _follow(_style(_source(), _follower("介绍2")), 1, 0)
    style = _follow(style, 1, None)
    follower = style.title_overlays[1]
    assert follower.time_source_id is None
    assert follower.show_mode == "custom"
    assert follower.custom_windows == [TitleTimeWindow(1_000, 5_000, 200, 400)]


def test_deleting_the_source_freezes_direct_followers() -> None:
    controller = TitleOverlaysController()
    style = _style(_source(), _follower("介绍2"), _follower("介绍3"))
    style = _follow(style, 1, 0)
    style = _follow(style, 2, 1)
    before = [
        title_show_specs(
            resolve_title_timing(style, overlay), TimingTrack(), duration_ms=60_000
        )
        for overlay in style.title_overlays[1:]
    ]
    after_style = Style(title_overlays=controller.delete_changes(style, 0)["title_overlays"])
    second, third = after_style.title_overlays
    assert second.time_source_id is None
    assert third.time_source_id == second.title_id
    after = [
        title_show_specs(
            resolve_title_timing(after_style, overlay),
            TimingTrack(),
            duration_ms=60_000,
        )
        for overlay in after_style.title_overlays
    ]
    assert after == before


def test_renaming_the_source_keeps_the_link() -> None:
    controller = TitleOverlaysController()
    style = _follow(_style(_source(), _follower("介绍2")), 1, 0)
    style = controller.update(style, 0, {"name": "介绍2"})
    assert controller.time_source_index(style, 1) == 0


def test_new_entries_never_inherit_an_identity() -> None:
    controller = TitleOverlaysController()
    style = _follow(_style(_source(), _follower("介绍2")), 1, 0)
    changes, index = controller.add_changes(style, style.title_overlays[1])
    entry = changes["title_overlays"][index]
    assert entry.title_id == "" and entry.time_source_id is None


def test_round_trip_and_duplicate_ids_on_load() -> None:
    style = _follow(_style(_source(), _follower("介绍2")), 1, 0)
    loaded = style_from_dict(style_to_dict(style))
    assert [o.title_id for o in loaded.title_overlays] == [
        o.title_id for o in style.title_overlays
    ]
    assert loaded.title_overlays[1].time_source_id == style.title_overlays[0].title_id

    payload = style_to_dict(style)
    payload["title_overlays"][1]["title_id"] = payload["title_overlays"][0]["title_id"]
    clashed = style_from_dict(payload)
    assert clashed.title_overlays[1].title_id == ""
    assert clashed.title_overlays[1].time_source_id == clashed.title_overlays[0].title_id


def test_legacy_titles_load_independent() -> None:
    payload = style_to_dict(_style(_source()))
    entry = payload["title_overlays"][0]
    assert "title_id" not in entry and "time_source_id" not in entry
    loaded = style_from_dict(payload).title_overlays[0]
    assert loaded.title_id == "" and loaded.time_source_id is None


@pytest.fixture
def panel():
    app = QApplication.instance() or QApplication([])
    widget = PropertyPanel()
    widget.set_style(_style(_source(), _follower("介绍2")))
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_card_combo_follows_and_locks_time_controls(panel) -> None:
    emitted: list[Style] = []
    panel.styleChanged.connect(emitted.append)
    card = panel._title_cards[1]
    combo = card.time_source_combo
    assert [combo.itemData(i) for i in range(combo.count())] == [None, 0]
    combo.setCurrentIndex(1)

    style = emitted[-1]
    assert style.title_overlays[1].time_source_id == style.title_overlays[0].title_id
    card = panel._title_cards[1]
    assert card.time_source_combo.currentData() == 0
    assert not card.mode_combo.isEnabled()
    assert not card.windows_container.isEnabled()
    assert not card.time_source_hint.isHidden()
    # 回显来源的时间（自定义模式 + 来源时间段）。
    assert card.mode_combo.currentData() == "custom"
    assert card.window_rows_windows() == [TitleTimeWindow(1_000, 5_000, 200, 400)]
    # 来源卡片不能反过来跟随自己的跟随者。
    source_combo = panel._title_cards[0].time_source_combo
    assert [source_combo.itemData(i) for i in range(source_combo.count())] == [None]

    card.time_source_combo.setCurrentIndex(0)
    card = panel._title_cards[1]
    assert emitted[-1].title_overlays[1].time_source_id is None
    assert card.mode_combo.isEnabled()
    assert card.time_source_hint.isHidden()
