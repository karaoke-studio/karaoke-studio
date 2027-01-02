"""SubtitleRenderWindow 的素材加载器测试。

通过 monkeypatch ``probe_media`` 避免真实 ffprobe 调用；通过
``QT_QPA_PLATFORM=offscreen`` 保证无显示器环境也能构造 Qt widget。
"""

from __future__ import annotations

import ast
import os
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
import sys
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, Qt  # noqa: E402
from PyQt6.QtGui import QColor, QImage  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402
from qfluentwidgets import (  # noqa: E402
    ComboBox,
    DoubleSpinBox,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SpinBox,
    TransparentToolButton,
)
import krok_helper  # noqa: E402, F401 - registers the bundled SUG source path
from strange_uta_game.backend.domain import (  # noqa: E402
    Character,
    Project,
    Sentence,
    Singer,
)
from strange_uta_game.backend.infrastructure.persistence.sug_io import (  # noqa: E402
    SugProjectParser,
)

from krok_helper.models import MediaInfo  # noqa: E402
from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    GuideSymbol,
    LyricsLayout,
    Style,
    TitleOverlay,
    SubtitleStyleScheme,
    TimingChar,
    TimingLine,
    TimingTrack,
    style_to_dict,
)
from krok_helper.subtitle_render.frontend import main_window as mw  # noqa: E402
from krok_helper.subtitle_render.frontend.editor.lyrics_list import COL_CONTENT, COL_LANE  # noqa: E402
from krok_helper.subtitle_render.frontend.project.source_watch import (  # noqa: E402
    SourceReloadDisposition,
    SubtitleSourceWatchRuntime,
    read_track_source,
    subtitle_source_key,
)
from krok_helper.subtitle_render.frontend.widgets.workspace_switcher import (  # noqa: E402
    WorkspaceSwitcher,
)


def test_main_window_uses_public_layout_diagnostics_boundary() -> None:
    source_path = Path("krok_helper/subtitle_render/frontend/main_window.py")
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    imported_modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    assert (
        "krok_helper.subtitle_render.engine.layout.display.diagnostics"
        in imported_modules
    )
    assert "krok_helper.subtitle_render.engine.painter" not in imported_modules


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _make_window(qapp, monkeypatch):
    monkeypatch.setattr(mw, "fluent_error", lambda *a, **k: None)
    monkeypatch.setattr(mw, "fluent_warning", lambda *a, **k: None)
    monkeypatch.setattr(
        mw.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    return mw.SubtitleRenderWindow(embedded=False)


def test_empty_project_background_picker_remembers_selected_folder(
    qapp, monkeypatch, tmp_path
):
    previous = tmp_path / "previous"
    previous.mkdir()
    selected_dir = tmp_path / "selected"
    selected_dir.mkdir()
    image = selected_dir / "background.png"
    win = _make_window(qapp, monkeypatch)
    win._last_initial_file_directory = str(previous)
    starts = []
    remembered = []
    loaded = []
    monkeypatch.setattr(
        mw.QFileDialog,
        "getOpenFileName",
        lambda _parent, _title, start, _filter: (starts.append(start), (str(image), ""))[1],
    )
    monkeypatch.setattr(win, "_schedule_persisted_state_save", lambda: remembered.append(True))
    monkeypatch.setattr(win, "load_background_image", lambda path: loaded.append(path))

    win._browse_background_image()
    win._browse_background_image()

    assert starts == [str(previous), str(selected_dir)]
    assert loaded == [image, image]
    assert win._last_initial_file_directory == str(selected_dir)
    assert remembered == [True]
    assert not win._project_dirty


def test_long_subtitle_source_name_does_not_expand_workspace(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.editor import lyrics_list

    painted_texts = []

    class RecordingPainter(lyrics_list.QStylePainter):
        def drawText(self, *args):
            painted_texts.append(args[-1])
            return super().drawText(*args)

    monkeypatch.setattr(lyrics_list, "QStylePainter", RecordingPainter)
    win = _make_window(qapp, monkeypatch)
    panel = win._lyrics_panel
    combo = panel._source_combo
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("歌", 1000)], end_ms=2000)])
    panel.set_track(track)
    panel.set_sources(["主字幕", "和声"], 0)
    win.resize(1440, 900)
    win.show()
    QTest.qWait(30)
    try:
        splitter = win._preview_splitter
        widths = splitter.sizes()
        window_size = win.size()
        minimum_width = panel.minimumSizeHint().width()
        long_name = "ヒミツ" + "非常长的字幕源名称" * 100
        panel.set_sources(["主字幕", long_name], 1)
        QTest.qWait(30)
        assert splitter.sizes() == widths
        assert win.size() == window_size
        assert panel.minimumSizeHint().width() == minimum_width
        assert combo.currentText() == long_name
        assert combo.itemText(1) == long_name
        assert combo.toolTip() == long_name
        assert combo.fontMetrics().horizontalAdvance(long_name) > combo.width()
        assert painted_texts[-1].endswith("…")
        assert painted_texts[-1] != long_name
        assert panel._settings_source_btn.geometry().right() <= panel._source_bar.width()
        # Resize and switch sources: the full name remains in the model/signals.
        win.resize(1250, 850)
        QTest.qWait(30)
        resized_widths = splitter.sizes()
        changed = []
        combo.currentTextChanged.connect(changed.append)
        combo.setCurrentIndex(0)
        combo.setCurrentIndex(1)
        QTest.qWait(30)
        assert changed == ["主字幕", long_name]
        assert splitter.sizes() == resized_widths
        assert not combo.grab().isNull()
        combo.setCurrentIndex(0)
        combo.grab()
        assert painted_texts[-1] == "主字幕"
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()


def _settle_watch_digest(runtime: SubtitleSourceWatchRuntime) -> None:
    """Commit pending digests the way the window's worker callback does."""
    plan = SubtitleSourceWatchRuntime.prepare_watch_sync(runtime.watch_entries())
    runtime.apply_watch_sync(plan)


def _runtime_reload(runtime, key: str, load_candidate, *, force_parse: bool = False):
    """Compose the worker read + GUI accept exactly like the window does."""
    state = runtime.state(key)
    assert state is not None
    readout = read_track_source(
        state.path,
        state.seen_digest,
        load_candidate,
        force_parse=force_parse,
    )
    return runtime.accept_readout(key, readout)


def _pump_until(qapp, predicate, timeout_s: float = 8.0) -> bool:
    """Spin the event loop until ``predicate()`` is true (async paths need it)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _reload_and_wait(qapp, win, key: str) -> None:
    """Trigger an external source reload and wait for the worker callback."""
    win._reload_external_subtitle_source(key)
    assert _pump_until(
        qapp,
        lambda: not win._source_reload_inflight
        and not win._watch_sync_inflight
        and not win._source_watch_runtime.pending_keys,
    ), "外部字幕源重载未在超时内完成"


# ---------------------------------------------------------------------------
# A1 字幕：填充左侧歌词列表
# ---------------------------------------------------------------------------


def test_legacy_project_load_migrates_spacing_to_used_layouts(qapp, monkeypatch, tmp_path):
    """schema<3 的旧工程装载时迁移：空格宽度绑定使用过的布局，方案槽位丢弃。"""
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "legacy.lrc"
    lrc.write_text("[00:01:00]a[00:02:00]b[00:03:00]\n", encoding="utf-8")
    style = Style(
        space_width_percent=20,
        layouts=[LyricsLayout(name="A", layout_id="a", line_alignments=["left"])],
        custom_style_schemes={"标题": SubtitleStyleScheme(space_width_percent=80)},
    )

    win._apply_project_data(
        {
            "schema_version": 2,
            "subtitle_path": str(lrc),
            "style": style_to_dict(style),
            "line_layout_indices": [1, 0],
        }
    )

    assert win._style.space_width_percent == 20
    assert win._style.layouts[0].space_width_percent == 20
    assert win._style.layouts[0].letter_spacing_px == 0
    assert win._style.custom_style_schemes["标题"].space_width_percent is None

    # v4 skips the old spacing migration, then freezes its still-empty layout
    # slots at their current effective values for the independent v5 format.
    win._apply_project_data(
        {
            "schema_version": 4,
            "subtitle_path": str(lrc),
            "style": style_to_dict(style),
            "line_layout_indices": [1, 0],
        }
    )
    assert win._style.layouts[0].space_width_percent == 20
    assert win._style.custom_style_schemes["标题"].space_width_percent == 80


def test_project_load_routes_tracks_window_refresh_by_platform(
    qapp, monkeypatch, tmp_path
):
    """打开/恢复工程的装配尾部按平台路由窗口重算：Windows 防抖转后台，其余同步。

    与拖入路径同款开关（2026-10 定位的「打开/恢复工程未响应」家族）：
    装载尾部与余白检查、GPU configure 并行竞争会饿死 GUI 线程。
    """
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "demo.lrc"
    lrc.write_text("[00:01:00]a[00:02:00]b\n", encoding="utf-8")
    data = {
        "schema_version": 4,
        "subtitle_path": str(lrc),
        "style": style_to_dict(Style()),
    }

    scheduled: list[object] = []
    sync_calls: list[bool] = []
    monkeypatch.setattr(
        win._tracks_window_refresh_timer, "start", lambda *a, **k: scheduled.append(a)
    )

    def _sync_spy() -> None:
        # 复刻真实守卫：装载中（_loading_project=True）的调用是空转，不计数。
        if not win._loading_project:
            sync_calls.append(True)

    monkeypatch.setattr(win, "_refresh_tracks_view_windows", _sync_spy)

    monkeypatch.setattr(mw, "_tracks_window_async_refresh_supported", lambda: True)
    win._apply_project_data(data)
    assert scheduled == [(250,)]
    assert sync_calls == []

    scheduled.clear()
    monkeypatch.setattr(mw, "_tracks_window_async_refresh_supported", lambda: False)
    win._apply_project_data(data)
    assert sync_calls == [True]
    assert scheduled == []
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_the_title_page_gets_lyrics_from_entry_to_exit_animation(qapp, monkeypatch):
    """标题时间条的灰底和字幕轨道的把手同源，按入场开始到退场结束算。"""
    win = _make_window(qapp, monkeypatch)
    line = TimingLine(chars=[TimingChar("A", 5000)], end_ms=6000)
    win._timing_track = TimingTrack(lines=[line])
    win._style = replace(win._style, line_lead_in_ms=1200, line_tail_ms=300, timing_offset_ms=50)
    win._tracks_view.set_display_windows([])
    assert win._title_context().lyrics == ((3850, 6350),)  # 排版还没算完时的估计

    refreshed: list[bool] = []
    monkeypatch.setattr(win._property_panel, "refresh_title_context", lambda: refreshed.append(True))
    win._tracks_view.set_timing_display_offset(700)
    win._on_tracks_view_windows_ready(win._tracks_window_generation, [{0: (2000, 9000)}])
    assert refreshed == [True]
    shift = win._current_roll_plan().lyric_shift_ms
    assert win._title_context().lyrics == ((2050 + shift, 9050 + shift),)
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_margin_check_waits_for_tracks_window_refresh(qapp, monkeypatch):
    """错峰：轨道窗口后台重算占用时余白检查让位排队，完成后立即释放。"""
    win = _make_window(qapp, monkeypatch)
    win._timing_track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("A", 1000)], end_ms=2000)]
    )

    win._tracks_window_worker_busy = True
    normal_delay = win._margin_check_timer.interval()
    win._margin_check_timer.setInterval(0)
    win._check_layout_margins()
    assert win._margin_check_timer.interval() == normal_delay > 0
    assert win._margin_check_waiting_for_tracks is True
    assert win._margin_check_busy is False, "占用中不得启动并行的余白检查线程"

    started: list[object] = []
    monkeypatch.setattr(
        win._margin_check_timer, "start", lambda *a, **k: started.append(a)
    )
    win._on_tracks_view_windows_ready(win._tracks_window_generation, None)
    assert win._margin_check_waiting_for_tracks is False
    assert started == [(0,)], "完成后应立即排程等待中的余白检查"

    # 无等待时的完成回调不得再触发余白检查。
    win._on_tracks_view_windows_ready(win._tracks_window_generation, None)
    assert started == [(0,)]
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_margin_check_runs_when_tracks_window_idle(qapp, monkeypatch):
    """无占用（macOS 同步路径 / 空闲）时余白检查照常直启。"""
    win = _make_window(qapp, monkeypatch)
    _use_fake_skia_diagnostics(monkeypatch, win)
    win._timing_track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("A", 1000)], end_ms=2000)]
    )
    assert win._tracks_window_worker_busy is False

    win._check_layout_margins()
    assert win._margin_check_busy is True
    assert win._margin_check_waiting_for_tracks is False

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        qapp.processEvents()
        if not win._margin_check_busy:
            break
        time.sleep(0.01)
    assert not win._margin_check_busy, "小轨道的后台余白检查应能正常完成"
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_drag_assembly_routes_tracks_window_refresh_by_platform(qapp, monkeypatch):
    """拖入/装配路径的轨道窗口重算按平台路由：Windows 后台线程，其余同步。

    大工程（≥300 内容句）拖入时同步整轨排版会把 UI 线程卡 6-95s，Windows
    直接标注「未响应」（2026-10 探针）。异步化只对已验证的 Windows 打开；
    macOS 预留接口走同步旧路径，真机验证后翻转开关即全平台异步。
    """
    win = _make_window(qapp, monkeypatch)
    win._timing_track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("A", 1000)], end_ms=2000)]
    )
    async_calls: list[bool] = []
    sync_calls: list[bool] = []
    monkeypatch.setattr(
        win, "_refresh_tracks_view_windows_async", lambda: async_calls.append(True)
    )
    monkeypatch.setattr(
        win, "_refresh_tracks_view_windows", lambda: sync_calls.append(True)
    )

    # 平台开关两个方向都验证：路由只看开关，不重复计算（每次恰好一条路径）。
    monkeypatch.setattr(mw, "_tracks_window_async_refresh_supported", lambda: True)
    win._sync_tracks_view()
    assert async_calls == [True]
    assert sync_calls == []

    monkeypatch.setattr(mw, "_tracks_window_async_refresh_supported", lambda: False)
    win._sync_tracks_view()
    assert sync_calls == [True]
    assert async_calls == [True]
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_drag_assembly_async_window_result_reaches_tracks_view(qapp, monkeypatch):
    """Windows 方向的端到端冒烟：异步重算结果最终推到轨道视图。"""
    if sys.platform != "win32":
        pytest.skip("异步拖入装配路由当前仅 Windows 启用")
    win = _make_window(qapp, monkeypatch)
    win._timing_track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("A", 1000)], end_ms=2000)]
    )
    win._sync_tracks_view()

    # Skia 字体先在 GUI 线程准备，后台重算随后才开始：等结果真正到达，
    # 不能只看 busy（准备期间 busy 尚未置位）。并行全量负载下字体准备
    # 可能超过 5 秒；结果一到就退出循环，宽限只影响失败时的等待。
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        qapp.processEvents()
        if not win._tracks_window_worker_busy and win._tracks_view._windows:
            break
        time.sleep(0.01)
    qapp.processEvents()
    assert not win._tracks_window_worker_busy
    assert win._tracks_view._windows, "异步窗口数据应经队列信号回到轨道视图"
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_load_subtitle_wires_preview_and_transport(qapp, monkeypatch, tmp_path):
    """A4：加载字幕后预览面板 / 时间轴滑块都应该联动起来。"""
    win = _make_window(qapp, monkeypatch)
    assert not win._preview_panel.is_populated()

    lrc = tmp_path / "demo.lrc"
    lrc.write_bytes(
        b"\xef\xbb\xbf"
        + (
            "[00:01:00]a[00:01:50]b[00:02:00]c[00:02:50]\r\n"
            "\r\n"
            "@Title=Foo\r\n"
        ).encode("utf-8")
    )
    track = win.load_from_lrc(lrc)
    assert track is not None

    # 预览面板被切到 populated 状态，canvas 拿到了 track
    assert win._preview_panel.is_populated()
    assert win._preview_panel.canvas._track is track

    # transport 滑块上限按 track 时长收敛（行末 2500ms）
    assert win._transport_bar._slider.maximum() == 2500
    assert win._preview_panel.canvas._duration_ms == 2500

    # 滑块拖动 → preview canvas 同步时间
    win._transport_bar.set_time(1700)
    assert win._preview_panel.canvas.current_time_ms == 1700


@pytest.mark.parametrize("suffix", [".lrc", ".kra"])
def test_external_subtitle_timestamp_change_hot_reloads_without_confirmation(
    qapp, monkeypatch, tmp_path, suffix
):
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / f"watched{suffix}"
    original = (
        "[00:01:00]a[00:01:50]b[00:02:00]\n"
        if suffix == ".lrc"
        else "[00:01.00]<00:01.00>a<00:01.50>b<00:02.00>\n"
    )
    updated = (
        "[00:02:00]a[00:02:50]b[00:03:00]\n"
        if suffix == ".lrc"
        else "[00:02.00]<00:02.00>a<00:02.50>b<00:03.00>\n"
    )
    lrc.write_text(
        original,
        encoding="utf-8-sig",
    )
    assert win.load_subtitle_source(lrc) is not None
    line = win._timing_track.lines[0]
    line.layout_index = 2
    line.guide_symbol = GuideSymbol(
        path_commands=(("M", 0.0, 0.0), ("L", 1.0, 1.0)),
    )
    line.inline_guide_symbols = {1: line.guide_symbol}
    line.chars[0].role_label = "手工角色"
    win._undo_stack.append(("keep",))
    win._transport_bar.set_time(1200)
    win._project_dirty = False
    notices: list[str] = []
    monkeypatch.setattr(
        mw.InfoBar,
        "success",
        lambda **kwargs: notices.append(kwargs["content"]),
    )
    monkeypatch.setattr(
        mw,
        "fluent_question",
        lambda *args, **kwargs: pytest.fail("纯时间变化不应要求确认"),
    )

    lrc.write_text(
        updated,
        encoding="utf-8-sig",
    )
    _reload_and_wait(qapp, win, win._subtitle_source_key(lrc))

    line = win._timing_track.lines[0]
    assert [char.start_ms for char in line.chars] == [2000, 2500]
    assert line.end_ms == 3000
    assert line.layout_index == 2
    assert line.guide_symbol is not None
    assert 1 in line.inline_guide_symbols
    assert line.chars[0].role_label == "手工角色"
    assert win._undo_stack[0] == ("keep",)
    assert win._transport_bar.current_time_ms == 1200
    assert win._project_dirty is True
    assert notices == [f"已自动载入 watched{suffix} 的最新时间轴。"]


@pytest.mark.parametrize("nicokara", [False, True])
def test_kra_main_and_extra_sources_roundtrip_and_reload(qapp, monkeypatch, tmp_path, nicokara):
    from krok_helper.subtitle_render.project.store import save_render_project

    def content(start, text):
        if nicokara:
            return (
                "@Title=曲名\n@Offset=-200\n"
                f"[00:{start:05.2f}]{text[0]}[00:{start+1:05.2f}]{text[1]}[00:{start+2:05.2f}]\n"
                f"@Ruby1={text[0]},あ\n"
            )
        return (
            f"[00:{start:05.2f}]<00:{start:05.2f}>{text[0]}"
            f"<00:{start+1:05.2f}>{text[1]}<00:{start+2:05.2f}>\n"
        )

    main = tmp_path / "main.kra"
    main.write_text(content(1, "ab"), encoding="utf-8")
    extra = tmp_path / "chorus.kra"
    extra.write_text(content(4, "xy"), encoding="utf-8")
    replacement = tmp_path / "replacement.kra"
    replacement.write_text(content(7, "cd"), encoding="utf-8")
    project = tmp_path / "song.yurika"
    win = _make_window(qapp, monkeypatch)
    reopened = None
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    try:
        # Existing drop and add-source actions both reach KRA parsing.
        win._load_dropped_subtitle(main)
        assert win._subtitle_path == main
        assert win.add_sug_as_extra_source(extra) is not None
        win._timing_track.lines[0].chars[0].role_label = "主唱配色"
        win._extra_sources[0].track.lines[0].chars[1].role_label = "和声配色"
        win._extra_sources[0].track.lines[0].display_start_override_ms = 3500
        win._extra_sources[0].track.lines[0].hidden = True
        save_render_project(project, win._current_project_data())
        win.close()

        reopened = _make_window(qapp, monkeypatch)
        assert reopened._open_project_path(project, confirm_discard=False)
        for _ in range(len(reopened._project_deferred_loads)):
            reopened._project_deferred_load_timer.stop()
            reopened._process_project_deferred_load()
        assert not reopened._project_deferred_loads
        assert reopened._subtitle_path == main
        assert [char.start_ms for char in reopened._timing_track.lines[0].chars] == [1000, 2000]
        assert reopened._timing_track.lines[0].end_ms == 3000
        assert reopened._timing_track.lines[0].chars[0].role_label == "主唱配色"
        if nicokara:
            assert reopened._timing_track.meta.title == "曲名"
            assert reopened._timing_track.meta.offset_ms == -200
            assert reopened._timing_track.rubies[0].reading == "あ"
        source = reopened._extra_sources[0]
        assert source.path == extra
        assert [char.text for char in source.track.lines[0].chars] == ["x", "y"]
        assert source.track.lines[0].chars[1].role_label == "和声配色"
        assert source.track.lines[0].display_start_override_ms == 3500
        assert source.track.lines[0].hidden

        extra.write_text(content(4.5, "xy"), encoding="utf-8")
        _reload_and_wait(qapp, reopened, reopened._subtitle_source_key(extra))
        line = reopened._extra_sources[0].track.lines[0]
        assert [char.start_ms for char in line.chars] == [4500, 5500]
        assert line.end_ms == 6500
        assert line.chars[1].role_label == "和声配色"
        assert line.display_start_override_ms == 3500
        assert line.hidden

        reopened._on_source_selected(1)
        reopened._load_dropped_subtitle(replacement)
        assert reopened._extra_sources[0].path == replacement
        assert [char.text for char in reopened._extra_sources[0].track.lines[0].chars] == ["c", "d"]
        assert reopened._subtitle_path == main
    finally:
        win.close()
        if reopened is not None:
            reopened.close()


@pytest.mark.parametrize("suffix", [".lrc", ".kra"])
@pytest.mark.parametrize("overlap", [False, True])
def test_normal_import_matches_original_path_without_group_prompt(qapp, monkeypatch, tmp_path, suffix, overlap):
    from copy import deepcopy
    from krok_helper.subtitle_render.sources.loader import SubtitleSourceLoader

    path = tmp_path / f"normal{suffix}"
    path.write_text(
        "[00:01:00]歌[00:03:00]\n"
        + ("[00:02:00]詞[00:04:00]\n" if overlap else "[00:04:00]詞[00:05:00]\n")
        + "@Ruby1=歌,うた\n@Offset=-200\n",
        encoding="utf-8-sig",
    )
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw, "fluent_choice", lambda *a, **k: pytest.fail("正常文件不应弹出分轨选项"))
    parsed = SubtitleSourceLoader.load_file(path)
    win._apply_timing_track(deepcopy(parsed), path, watch_source=True)
    expected_track = deepcopy(win._timing_track)
    expected_project = win._current_project_data()
    win.load_subtitle_source(path)
    assert win._timing_track == expected_track
    assert win._current_project_data() == expected_project
    assert "source_line_group" not in expected_project
    assert win._extra_sources == []


def _grouped_lyrics(first="01:00", second="01:50"):
    return (
        f"[00:{first}]歌[00:02:00]\n[00:03:00]詞[00:04:00]\n"
        f"[00:{second}]声[00:02:50]\n[00:03:50]音[00:04:50]\n"
        "@Ruby1=歌,うた\n@Ruby2=声,こえ\n@Offset=-200\n"
    )


@pytest.mark.parametrize("choice", [1, 2])
def test_backwards_import_keep_single_or_cancel(qapp, monkeypatch, tmp_path, choice):
    from copy import deepcopy
    from krok_helper.subtitle_render.sources.loader import SubtitleSourceLoader

    path = tmp_path / "groups.kra"
    path.write_text(_grouped_lyrics(), encoding="utf-8-sig")
    win = _make_window(qapp, monkeypatch)
    old = TimingTrack(lines=[TimingLine(chars=[TimingChar("旧", 0)], end_ms=1000)])
    win._apply_timing_track(old, None)
    old_project = deepcopy(win._current_project_data())
    prompts = []
    def choose(*args, **kwargs):
        prompts.append(kwargs)
        return choice
    monkeypatch.setattr(mw, "fluent_choice", choose)
    loaded = win.load_subtitle_source(path)
    assert len(prompts) == 1
    assert prompts[0]["default"] == 1
    assert win._extra_sources == []
    if choice == 2:
        assert loaded is None
        assert win._timing_track is old
        assert win._current_project_data() == old_project
    else:
        assert len(loaded.lines) == 4
        assert loaded.source_line_group is None
        win._apply_timing_track(deepcopy(SubtitleSourceLoader.load_file(path)), path, watch_source=True)
        assert win._timing_track == loaded


def test_grouped_import_roundtrip_reload_and_replacement(qapp, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.project.store import save_render_project

    path = tmp_path / "groups.kra"
    path.write_text(_grouped_lyrics(), encoding="utf-8-sig")
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw, "fluent_choice", lambda *a, **k: 0)
    errors = []
    monkeypatch.setattr(win, "_show_error_info_bar", lambda *a, **k: errors.append(a))
    win._load_dropped_subtitle(path)
    assert len(win._timing_track.lines) == 2
    assert len(win._extra_sources) == 1
    extra = win._extra_sources[0].track
    assert [line.chars[0].text for line in extra.lines] == ["声", "音"]
    assert extra.rubies[0].target_line_index == 0
    layout_id = extra.page_plan.sections[0].pages[0].layout_id
    layout = next(item for item in win._style.layouts if item.layout_id == layout_id)
    assert layout.line_y_position == "top"
    assert win._undo_stack == []
    win._timing_track.lines[0].chars[0].role_label = "主唱"
    extra.lines[0].chars[0].role_label = "应答"
    extra.lines[0].display_end_override_ms = 2800
    extra.display_timing.follow_main = False
    extra.display_timing.overrides = {"line_lead_in_ms": 500}
    project = tmp_path / "groups.yurika"
    save_render_project(project, win._current_project_data())
    win.close()

    reopened = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw, "fluent_choice", lambda *a, **k: pytest.fail("工程重开不应重新询问分轨"))
    monkeypatch.setattr(reopened, "_show_error_info_bar", lambda *a, **k: errors.append(a))
    assert reopened._open_project_path(project, confirm_discard=False)
    while reopened._project_deferred_loads:
        reopened._project_deferred_load_timer.stop()
        reopened._process_project_deferred_load()
    assert len(reopened._timing_track.lines) == 2
    assert len(reopened._extra_sources) == 1
    assert reopened._timing_track.lines[0].chars[0].role_label == "主唱"
    assert reopened._extra_sources[0].track.lines[0].chars[0].role_label == "应答"
    path.write_text(_grouped_lyrics("01:10", "01:60"), encoding="utf-8-sig")
    _reload_and_wait(qapp, reopened, reopened._subtitle_source_key(path))
    main = reopened._timing_track
    extra = reopened._extra_sources[0].track
    assert main.lines[0].chars[0].start_ms == 1100
    assert extra.lines[0].chars[0].start_ms == 1600
    assert main.lines[0].chars[0].role_label == "主唱"
    assert extra.lines[0].chars[0].role_label == "应答"
    assert extra.lines[0].display_end_override_ms == 2800
    assert extra.display_timing.follow_main is False
    assert extra.display_timing.overrides == {"line_lead_in_ms": 500}
    assert extra.page_plan.sections[0].pages[0].layout_id == layout_id
    assert errors == []
    # The settings refresh path also parses the whole file before selecting
    # the saved group, preserving independent overlays on each track.
    refreshed, parsed, conflicts = reopened._build_refreshed_track(
        1, extra.loading_settings_snapshot, mode="custom", preserve_page_structure=True,
    )
    assert len(refreshed.lines) == 2
    assert refreshed.lines[0].chars[0].role_label == "应答"
    assert refreshed.source_line_group == extra.source_line_group
    assert conflicts == ()
    # Incompatible structure must preserve every track atomically.
    path.write_text("[00:00:00]新增[00:00:50]\n" + _grouped_lyrics(), encoding="utf-8-sig")
    _reload_and_wait(qapp, reopened, reopened._subtitle_source_key(path))
    assert reopened._timing_track is main
    assert reopened._extra_sources[0].track is extra
    assert errors and "重新导入" in errors[-1][1]
    replacement = tmp_path / "normal.lrc"
    replacement.write_text("[00:01:00]新[00:02:00]\n", encoding="utf-8")
    reopened.load_subtitle_source(replacement)
    assert reopened._extra_sources == []
    assert reopened._timing_track.source_line_group is None
    assert "source_line_group" not in reopened._current_project_data()
    reopened.close()


def test_source_change_during_group_choice_is_rechecked_before_import(qapp, monkeypatch, tmp_path):
    path = tmp_path / "groups.kra"
    path.write_text(_grouped_lyrics(), encoding="utf-8-sig")
    win = _make_window(qapp, monkeypatch)
    def choose(*args, **kwargs):
        path.write_text(_grouped_lyrics("01:10", "01:60"), encoding="utf-8-sig")
        return 0
    monkeypatch.setattr(mw, "fluent_choice", choose)
    win.load_subtitle_source(path)
    assert win._timing_track.lines[0].chars[0].start_ms == 1100
    assert win._extra_sources[0].track.lines[0].chars[0].start_ms == 1600


def test_new_session_during_group_choice_cancels_the_old_import(qapp, monkeypatch, tmp_path):
    path = tmp_path / "groups.kra"
    path.write_text(_grouped_lyrics(), encoding="utf-8-sig")
    win = _make_window(qapp, monkeypatch)
    old = TimingTrack(lines=[TimingLine(chars=[TimingChar("旧", 0)], end_ms=1000)])
    win._apply_timing_track(old, None)
    def choose(*args, **kwargs):
        win._begin_project_generation()
        return 0
    monkeypatch.setattr(mw, "fluent_choice", choose)
    assert win.load_subtitle_source(path) is None
    assert win._timing_track is old
    assert win._extra_sources == []


def test_lyrics_eyes_batch_undo_and_track_isolation(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    main, extra = tmp_path / "main.sug", tmp_path / "extra.sug"
    for path in (main, extra):
        _save_timing_sug(path, [("歌", 1000, 1800), ("曲", 2000, 2800), ("詞", 3000, 3800)])
    assert win.load_from_sug(main)
    assert win.add_sug_as_extra_source(extra)
    win._on_source_selected(0)
    panel = win._lyrics_panel
    table = panel.table_widget
    header = table.verticalHeader()
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.show()
    qapp.processEvents()
    win._project_dirty = False
    win._clear_undo_history()
    main_lines = win._timing_track.lines
    extra_lines = win._extra_sources[0].track.lines
    assert not panel._show_all_btn.isEnabled()
    assert header.isVisible() and panel.row_kind(0) == "section_marker"

    def click_eye(row):
        pos = QPoint(header.width() // 2, header.sectionViewportPosition(row) + header.sectionSize(row) // 2)
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=pos)

    panel.select_rows([0, 2])
    click_eye(0)
    assert not win._undo_stack
    click_eye(panel._display_row_for_track_line(2))
    assert panel.selected_lyric_rows() == [0, 2]
    assert [line.hidden for line in main_lines] == [True, False, True]
    assert not any(line.hidden for line in extra_lines)
    assert len(win._undo_stack) == 1 and win._project_dirty
    click_eye(panel._display_row_for_track_line(1))
    assert all(line.hidden for line in main_lines)
    assert not panel._hide_all_btn.isEnabled()
    win._undo_edit()
    assert [line.hidden for line in main_lines] == [True, False, True]
    panel._show_all_btn.click()
    assert not any(line.hidden for line in main_lines)
    win._on_source_selected(1)
    panel._hide_all_btn.click()
    assert all(line.hidden for line in extra_lines) and not panel._hide_all_btn.isEnabled()
    win._undo_edit()
    win._undo_edit()
    assert [line.hidden for line in main_lines] == [True, False, True]
    assert not any(line.hidden for line in extra_lines) and not panel._show_all_btn.isEnabled()
    win._redo_edit()
    win._redo_edit()
    assert all(line.hidden for line in extra_lines) and not any(line.hidden for line in main_lines)
    row = panel._display_row_for_track_line(1)
    pos = QPoint(header.width() // 2, header.sectionViewportPosition(row) + header.sectionSize(row) // 2)
    QTest.mousePress(header.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    win._on_source_selected(0)
    QTest.mouseRelease(header.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert not any(line.hidden for line in main_lines)
    panel.set_title(TitleOverlay(text_template="Title"))
    assert header.isHidden() and panel._show_all_btn.isHidden() and panel._hide_all_btn.isHidden()
    win.hide()


def test_sug_hidden_sentence_survives_hot_reload_and_project_reopen(qapp, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.project.store import save_render_project

    path = tmp_path / "lyrics.sug"
    _save_timing_sug(path, [("歌", 1000, 1800), ("歌", 2000, 2800)])
    project = SugProjectParser.load(str(path))
    first, second = project.sentences
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: True)
    assert win.load_from_sug(path)
    original = path.read_bytes()
    win._on_line_visibility_requested([1], True)
    assert win._current_project_data()["hidden_lines"] == {
        "sug_track": [project.id, project.active_track_id], "sentence_ids": [second.id],
    }
    saved = tmp_path / "lines.yurika"
    save_render_project(saved, win._current_project_data())
    assert path.read_bytes() == original

    # Swap only the sentence IDs. Identical text and times must not mask this edit.
    first.id, second.id = second.id, first.id
    SugProjectParser.save(project, str(path))
    _reload_and_wait(qapp, win, win._subtitle_source_key(path))
    assert [line.hidden for line in win._timing_track.lines] == [True, False]
    assert not win._undo_stack

    # Reopen the saved project with another repetition inserted and the original edited.
    project.sentences.insert(0, Sentence(singer_id="main", characters=[
        replace(first.characters[0], timestamps=[100], sentence_end_ts=700),
    ]))
    first.characters[0].char = "曲"
    first.characters[0].timestamps = [1200]
    SugProjectParser.save(project, str(path))
    assert win._open_project_path(saved, confirm_discard=False)
    lines = win._timing_track.lines
    assert [line.hidden for line in lines] == [False, True, False]
    assert lines[1].sug_line_id[-1] == first.id and lines[1].chars[0].text == "曲"
    win._lyrics_panel._show_all_btn.click()
    assert "hidden_lines" not in win._current_project_data()

    # A replacement with identical text and timing but a new ID must remain visible.
    first.id = "replacement"
    SugProjectParser.save(project, str(path))
    warnings = []
    monkeypatch.setattr(mw, "fluent_warning", lambda _owner, _title, body: warnings.append(body))
    assert win._open_project_path(saved, confirm_discard=False)
    assert not any(line.hidden for line in win._timing_track.lines)
    assert any("隐藏" in body for body in warnings)


def test_external_sug_timestamp_change_uses_same_hot_reload_path(
    qapp, monkeypatch, tmp_path
):
    singer = Singer(id="main", name="主唱", color="#ff0000", is_default=True)
    char = Character(
        char="歌",
        check_count=1,
        timestamps=[1000],
        sentence_end_ts=1800,
        is_sentence_end=True,
        is_line_end=True,
        singer_id=singer.id,
    )
    project = Project(
        singers=[singer],
        sentences=[Sentence(singer_id=singer.id, characters=[char])],
    )
    sug = tmp_path / "watched.sug"
    SugProjectParser.save(project, str(sug))
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug) is not None
    win._timing_track.lines[0].layout_index = 3
    win._project_dirty = False
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(
        mw,
        "fluent_question",
        lambda *args, **kwargs: pytest.fail("纯时间变化不应要求确认"),
    )

    char.timestamps = [2300]
    char.sentence_end_ts = 3100
    SugProjectParser.save(project, str(sug))
    _reload_and_wait(qapp, win, win._subtitle_source_key(sug))

    line = win._timing_track.lines[0]
    assert line.chars[0].start_ms == 2300
    assert line.end_ms == 3100
    assert line.layout_index == 3
    assert win._project_dirty is True


def _save_timing_sug(path: Path, lines: list[tuple[str, int, int]]) -> None:
    """写一个最小 SUG：每元素为 (文本, 字起始 ms, 行末 ms) 的一行歌词。"""
    singer = Singer(id="main", name="主唱", color="#ff0000", is_default=True)
    sentences = [
        Sentence(
            singer_id=singer.id,
            characters=[
                Character(
                    char=text,
                    check_count=1,
                    timestamps=[start_ms],
                    sentence_end_ts=end_ms,
                    is_sentence_end=True,
                    is_line_end=True,
                    singer_id=singer.id,
                )
            ],
        )
        for text, start_ms, end_ms in lines
    ]
    project = Project(singers=[singer], sentences=sentences)
    project.id = path.stem
    project.active_track_id = project.primary_track_id = project.tracks[0].id = "main"
    SugProjectParser.save(project, str(path))


def _shift_sug_timing(path: Path, delta_ms: int) -> None:
    """在原项目上平移时间轴，保留每句歌词的 ID。"""
    project = SugProjectParser.load(str(path))
    for sentence in project.sentences:
        sentence.shift_times(delta_ms)
    SugProjectParser.save(project, str(path))


@pytest.mark.parametrize("emptied", ["primary", "extra"])
def test_emptied_sug_keeps_lyrics_panel_and_source_bar(
    qapp, monkeypatch, tmp_path, emptied
):
    """SUG 里删光歌词后热重载：歌词面板不能退回拖入空态，其他轨照常可切换。"""
    main = tmp_path / "main.sug"
    extra = tmp_path / "extra.sug"
    _save_timing_sug(main, [("歌", 1000, 1800)])
    _save_timing_sug(extra, [("词", 3300, 4100)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(main) is not None
    assert win.add_sug_as_extra_source(extra) is not None
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: True)
    active = 0 if emptied == "primary" else 1
    win._lyrics_panel._source_combo.setCurrentIndex(active)
    assert win._active_source_index == active
    source_count = win._lyrics_panel._source_combo.count()

    target = main if emptied == "primary" else extra
    _save_timing_sug(target, [])
    _reload_and_wait(qapp, win, win._subtitle_source_key(target))

    emptied_track = win._timing_track if emptied == "primary" else win._extra_sources[0].track
    assert emptied_track.lines == []
    panel = win._lyrics_panel
    assert panel.is_populated()
    assert panel._source_bar.isVisibleTo(panel)
    assert panel._source_combo.count() == source_count
    assert panel.table_widget.rowCount() == 0
    # 另一轨的歌词仍可切回查看
    other = 1 - active
    panel._source_combo.setCurrentIndex(other)
    assert win._active_source_index == other
    assert [row.kind for row in panel._presentation_rows].count("lyric") == 1


def test_sug_directory_change_preserves_translation_timing(qapp, monkeypatch, tmp_path):
    """同目录自动保存不应重载，原子替换改轴时应保留翻译轨的独立时间。"""
    main = tmp_path / "main.sug"
    translation = tmp_path / "translation.sug"
    _save_timing_sug(main, [("歌", 1000, 1800)])
    _save_timing_sug(translation, [("词", 3300, 4100)])
    win = _make_window(qapp, monkeypatch)
    # 只投递目录通知，覆盖平台未送达 fileChanged 的原子替换路径。
    win._source_watcher.blockSignals(True)
    assert win.load_from_sug(main) is not None
    assert win.add_sug_as_extra_source(translation) is not None

    def settled():
        return (
            not win._watch_sync_inflight
            and not win._source_reload_inflight
            and not win._source_watch_runtime.pending_keys
        )

    assert _pump_until(qapp, settled)
    panel = win._property_panel
    panel._timing_scope_combo.setCurrentIndex(1)
    panel._timing_follow_switch.setChecked(False)
    panel._line_lead_slider.setValue(1234)
    panel._line_tail_slider.setValue(2345)
    track = win._extra_sources[0].track
    overrides = dict(track.display_timing.overrides)
    win._project_dirty = False
    parsed = []
    load_axes = win._subtitle_source_loader.load_sug_axes

    def record_parse(path, **kwargs):
        parsed.append(path)
        return load_axes(path, **kwargs)

    monkeypatch.setattr(win._subtitle_source_loader, "load_sug_axes", record_parse)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    (tmp_path / "main.sug.autosave").write_bytes(main.read_bytes())
    win._on_subtitle_source_directory_changed(str(tmp_path))
    assert _pump_until(qapp, settled)
    assert win._extra_sources[0].track is track
    assert not win._project_dirty
    assert not parsed

    replacement = tmp_path / "replacement.sug"
    edited = SugProjectParser.load(str(translation))
    char = edited.sentences[0].characters[0]
    char.timestamps = [4400]
    char.sentence_end_ts = 5200
    SugProjectParser.save(edited, str(replacement))
    replacement.replace(translation)
    win._on_subtitle_source_directory_changed(str(tmp_path))
    assert _pump_until(qapp, settled)
    assert parsed == [translation]
    updated = win._extra_sources[0].track
    assert updated.lines[0].chars[0].start_ms == 4400
    assert not updated.display_timing.follow_main
    assert updated.display_timing.overrides == overrides
    assert not panel._timing_follow_switch.isChecked()
    assert panel._line_lead_slider.value() == 1234
    assert panel._line_tail_slider.value() == 2345
    assert win._project_dirty


def _save_grouped_sug(
    path: Path,
    lines: list[tuple[str, str, int, int]],
    groups: list[tuple[str, list[str], bool]],
) -> None:
    """写一个带分色分轴计划的 SUG：每元素为 (歌手id, 文本, 起始, 行末)。"""
    from strange_uta_game.backend.domain import AxisGroup

    singers = [
        Singer(id="a", name="主唱", color="#ff0000", is_default=True),
        Singer(id="b", name="和声", color="#00ff00"),
    ]
    sentences = [
        Sentence(
            singer_id=singer_id,
            characters=[
                Character(
                    char=text,
                    check_count=1,
                    timestamps=[start_ms],
                    sentence_end_ts=end_ms,
                    is_sentence_end=True,
                    is_line_end=True,
                    singer_id=singer_id,
                )
            ],
        )
        for singer_id, text, start_ms, end_ms in lines
    ]
    project = Project(singers=singers, sentences=sentences)
    # Simulate edits to the same SUG project, retaining persisted output IDs.
    project.id = path.stem
    project.active_track_id = project.primary_track_id = project.tracks[0].id = "main"
    project.set_axis_groups(
        [AxisGroup(id=name, name=name, singer_ids=ids, is_primary=primary) for name, ids, primary in groups]
    )
    SugProjectParser.save(project, str(path))


def test_workflow_handoff_splits_grouped_sug_into_sources(qapp, monkeypatch, tmp_path):
    """第 4→5 步交接：带 axis_groups 的 .sug 拆成主字幕 + 分组副字幕源。"""
    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win = _make_window(qapp, monkeypatch)

    returned = win.load_or_reload_sug(sug)

    assert returned is win._timing_track
    assert ["".join(ch.text for ch in line.chars) for line in win._timing_track.lines] == ["君"]
    assert [source.name for source in win._extra_sources] == ["副轴"]
    assert [
        "".join(ch.text for ch in line.chars) for line in win._extra_sources[0].track.lines
    ] == ["酱"]
    assert win._extra_sources[0].sug_axis_singer_ids == frozenset({"b"})
    assert win._project_document.subtitle_axis_singer_ids == frozenset({"a"})
    # 主分组名跟随主字幕槽位展示（下拉附注、底部轨道直接用组名），其余分组
    # 各用自己的组名列为副字幕源。
    assert win._project_document.subtitle_axis_name == "主轴"
    combo = win._lyrics_panel._source_combo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "主字幕（主轴）", "副轴", "标题 1"
    ]
    # 底部轨道 T1 恒标注「主字幕」，副轴车道用各自分组名。
    win._sync_tracks_view()
    assert [lane.name for lane in win._tracks_view._lanes] == ["主字幕", "副轴"]


def test_workflow_handoff_same_groups_reload_updates_all_axes(
    qapp, monkeypatch, tmp_path
):
    """分组不变、纯改时间：主轴与轴副源都走增量合并，本地编辑保留。"""
    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    win._timing_track.lines[0].layout_index = 2
    win._extra_sources[0].track.lines[0].chars[0].role_label = "手工角色"
    win._project_dirty = False
    notices: list[str] = []
    monkeypatch.setattr(
        mw.InfoBar, "success", lambda **kwargs: notices.append(kwargs["content"])
    )
    monkeypatch.setattr(
        mw,
        "fluent_question",
        lambda *args, **kwargs: pytest.fail("纯时间变化不应要求确认"),
    )

    _shift_sug_timing(sug, delta_ms=300)
    win.load_or_reload_sug(sug)

    assert win._timing_track.lines[0].chars[0].start_ms == 1300
    assert win._timing_track.lines[0].layout_index == 2
    extra_line = win._extra_sources[0].track.lines[0]
    assert extra_line.chars[0].start_ms == 2300
    assert extra_line.chars[0].role_label == "手工角色"
    assert win._project_dirty is True
    assert notices == ["已自动载入 grouped.sug 的最新时间轴。"]


def test_workflow_handoff_group_added_after_single_load_splits(qapp, monkeypatch, tmp_path):
    """单轴加载后 SUG 里新增分组：重交接整体重装为分轴。"""
    sug = tmp_path / "late.sug"
    _save_grouped_sug(sug, [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)], [])
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    assert win._extra_sources == []
    notices: list[str] = []
    monkeypatch.setattr(
        mw.InfoBar, "success", lambda **kwargs: notices.append(kwargs["content"])
    )

    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win.load_or_reload_sug(sug)

    assert [source.name for source in win._extra_sources] == ["副轴"]
    assert win._project_document.subtitle_axis_singer_ids == frozenset({"a"})
    assert [
        "".join(ch.text for ch in line.chars) for line in win._timing_track.lines
    ] == ["君"]
    assert any("重新分轴" in notice for notice in notices)


def _refresh_single_source(win, index: int) -> bool:
    track = win._track_by_index(index)
    assert track is not None
    return win._refresh_track_indices(
        [index],
        {index: (track.loading_settings_mode, win._effective_loading_settings(track))},
    )


def _sug_with_singer_guides(path: Path):
    """A 连唱两行，第二行中途换 B，行首头像开关只影响第二行。"""
    from PIL import Image

    def sentence(text, singers, start):
        chars = [
            Character(char=word, singer_id=singer, check_count=1, timestamps=[start + i * 200])
            for i, (word, singer) in enumerate(zip(text, singers))
        ]
        chars[-1].is_sentence_end = chars[-1].is_line_end = True
        chars[-1].sentence_end_ts = start + len(text) * 200
        return Sentence(singer_id=singers[0], characters=chars)

    project = Project(
        singers=[Singer(id=s, name=s, color="#123456", is_default=s == "A") for s in "AB"],
        sentences=[sentence("甲", "A", 1000), sentence("乙丙丁", "AAB", 3000)],
    )
    tags = {"custom": ["@Emoji=【A】,a.png", "@Emoji=【B】,b.png"]}
    for name in ("a.png", "b.png"):
        Image.new("RGB", (8, 8), "red").save(path.parent / name)
    SugProjectParser.save(project, str(path), nicokara_tags=tags)
    return project, tags


def _guide_cells(line):
    from krok_helper.subtitle_render.engine.guide import render_line_with_guide_symbols

    return [
        char.vector_glyph.name if char.vector_glyph else char.text
        for char in render_line_with_guide_symbols(line).chars
    ]


def test_sug_singer_guides_refresh_after_undo_and_redo(qapp, monkeypatch, tmp_path):
    main, extra = tmp_path / "main.sug", tmp_path / "extra.sug"
    _sug_with_singer_guides(main)
    _sug_with_singer_guides(extra)
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: pytest.fail(args[2]))
    off = replace(win._subtitle_loading_defaults, sug_singer_guide_each_line=False)
    on = replace(off, sug_singer_guide_each_line=True)
    win._subtitle_loading_defaults = off
    assert win.load_from_sug(main)
    assert win.add_sug_as_extra_source(extra)
    win._extra_sources[0].track.lines[1].chars[0].role_label = "手动"

    def refresh(settings):
        return win._refresh_track_indices([0, 1], {i: ("custom", settings) for i in (0, 1)})

    assert refresh(on)
    win._undo_edit()
    assert refresh(off)
    for track in win._all_tracks():
        assert _guide_cells(track.lines[1]) == ["乙", "丙", "N3 Emoji 【B】", "丁"]
    assert win._extra_sources[0].track.lines[1].chars[0].role_label == "手动"

    assert refresh(on)
    win._undo_edit()
    win._redo_edit()
    assert refresh(on)
    for track in win._all_tracks():
        assert _guide_cells(track.lines[1]) == ["N3 Emoji 【A】", "乙", "丙", "N3 Emoji 【B】", "丁"]
    assert win._extra_sources[0].track.lines[1].chars[1].role_label == "手动"


@pytest.mark.parametrize("enable,insert_at", [(True, 2), (False, 1)])
def test_sug_singer_guides_reopen_after_adding_line(
    qapp, monkeypatch, tmp_path, enable, insert_at
):
    from krok_helper.subtitle_render.project.store import save_render_project

    path, saved = tmp_path / "song.sug", tmp_path / "song.yurika"
    project, tags = _sug_with_singer_guides(path)
    win = _make_window(qapp, monkeypatch)
    win._source_watcher.blockSignals(True)
    win._subtitle_loading_defaults = replace(
        win._subtitle_loading_defaults, sug_singer_guide_each_line=not enable
    )
    assert win.load_from_sug(path)
    line = win._timing_track.lines[1]
    first_word = next(i for i, char in enumerate(line.chars) if char.text == "乙")
    line.chars[first_word].role_label = "手动"
    line.inline_guide_symbols[first_word + 1] = GuideSymbol(
        name="风车", path_commands=(("M", 0, 0), ("L", 5, -5), ("Z",))
    )
    save_render_project(saved, win._current_project_data())

    ms = 2000 if insert_at == 1 else 5000
    project.sentences.insert(insert_at, Sentence(singer_id="A", characters=[
        replace(project.sentences[0].characters[0], char="新", timestamps=[ms], sentence_end_ts=ms + 200)
    ]))
    SugProjectParser.save(project, str(path), nicokara_tags=tags)
    win._subtitle_loading_defaults = replace(
        win._subtitle_loading_defaults, sug_singer_guide_each_line=enable
    )
    assert win._open_project_path(saved, confirm_discard=False)
    lines = win._timing_track.lines
    assert _guide_cells(lines[insert_at]) == (["N3 Emoji 【A】", "新"] if enable else ["新"])
    edited = next(row for row in lines if row.sug_line_id == line.sug_line_id)
    prefix = ["N3 Emoji 【A】"] if enable else []
    assert _guide_cells(edited) == prefix + ["乙", "风车", "N3 Emoji 【B】", "丁"]
    assert edited.chars[len(prefix)].role_label == "手动"


def test_manual_refresh_axis_extra_keeps_group_filter(qapp, monkeypatch, tmp_path):
    """刷新分组副源：只重读该分组的行，不混入其他分组，轴基线正确推进。"""
    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    win._extra_sources[0].track.lines[0].chars[0].role_label = "手工角色"
    win._project_dirty = False
    monkeypatch.setattr(
        mw,
        "fluent_question",
        lambda *args, **kwargs: pytest.fail("纯时间刷新不应要求确认"),
    )

    _save_grouped_sug(
        sug,
        [("a", "君", 1300, 1700), ("b", "酱", 2300, 2700)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    assert _refresh_single_source(win, 1)

    extra = win._extra_sources[0]
    texts = [
        "".join(ch.text for ch in line.chars) for line in extra.track.lines
    ]
    # 只有和声组自己的行，且新时间生效、本地角色保留
    assert texts == ["酱"]
    assert extra.track.lines[0].chars[0].start_ms == 2300
    assert extra.track.lines[0].chars[0].role_label == "手工角色"
    # 主轴不受刷新影响；轴基线推进到新解析
    assert win._timing_track.lines[0].chars[0].start_ms == 1000
    assert extra.source_baseline.lines[0].chars[0].start_ms == 2300


def _write_two_line_lrc(path: Path, second_line_tag: str) -> None:
    """两行间隔 < 分段阈值的 LRC：自动布局为单段单页两行。

    ``second_line_tag`` 是第二行的时间标签（如 ``[00:02:10]``）。"""
    path.write_text(
        "[00:01:00]a[00:01:50]b[00:02:00]\n"
        f"{second_line_tag}c[00:03:00]d[00:03:50]\n",
        encoding="utf-8-sig",
    )


def test_manual_refresh_preserve_choice_keeps_manual_page_structure(
    qapp, monkeypatch, tmp_path
):
    """有手工分页时刷新弹三选：选「保留手工结构」→ 只刷新内容与时间。"""
    from krok_helper.subtitle_render.domain.timing import (
        TrackPage,
        TrackPagePlan,
        TrackSection,
    )

    lrc = tmp_path / "manual-structure.lrc"
    _write_two_line_lrc(lrc, "[00:02:10]")
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_lrc(lrc) is not None
    track = win._timing_track
    # 自动计划为单页两行；手工改成同段两页各一行
    track.page_plan = TrackPagePlan([TrackSection([TrackPage(1), TrackPage(1)])])
    mw.project_page_plan_to_legacy_fields(track, win._style)
    assert mw.page_plan_has_manual_changes(track, win._style) is True

    choices: list[dict] = []
    monkeypatch.setattr(
        mw,
        "fluent_choice",
        lambda *args, **kwargs: (choices.append(kwargs), 0)[1],
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    _write_two_line_lrc(lrc, "[00:02:50]")

    assert _refresh_single_source(win, 0)
    track = win._timing_track  # 刷新会替换 track 对象，重取引用

    assert len(choices) == 1
    assert choices[0]["default"] == 2  # 默认焦点在「取消」，防误触
    assert track.lines[1].chars[0].start_ms == 2500
    assert [
        [page.line_count for page in section.pages]
        for section in track.page_plan.sections
    ] == [[1, 1]]
    assert mw.page_plan_has_manual_changes(track, win._style) is True
    assert win._last_refresh_preserved_manual is True


def test_manual_refresh_regenerate_choice_rebuilds_page_structure(
    qapp, monkeypatch, tmp_path
):
    """三选选「全部重新生成」：与旧行为一致，手工结构按加载设置重建。"""
    from krok_helper.subtitle_render.domain.timing import (
        TrackPage,
        TrackPagePlan,
        TrackSection,
    )

    lrc = tmp_path / "manual-regenerate.lrc"
    _write_two_line_lrc(lrc, "[00:02:10]")
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_lrc(lrc) is not None
    track = win._timing_track
    track.page_plan = TrackPagePlan([TrackSection([TrackPage(1), TrackPage(1)])])
    mw.project_page_plan_to_legacy_fields(track, win._style)

    monkeypatch.setattr(mw, "fluent_choice", lambda *args, **kwargs: 1)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    _write_two_line_lrc(lrc, "[00:02:50]")

    assert _refresh_single_source(win, 0)
    track = win._timing_track  # 刷新会替换 track 对象，重取引用

    assert track.lines[1].chars[0].start_ms == 2500
    assert [
        [page.line_count for page in section.pages]
        for section in track.page_plan.sections
    ] == [[2]]
    assert mw.page_plan_has_manual_changes(track, win._style) is False
    assert win._last_refresh_preserved_manual is False


def test_manual_refresh_cancel_keeps_track_untouched(qapp, monkeypatch, tmp_path):
    """三选选「取消」：不重读文件、不动轨道。"""
    from krok_helper.subtitle_render.domain.timing import (
        TrackPage,
        TrackPagePlan,
        TrackSection,
    )

    lrc = tmp_path / "manual-cancel.lrc"
    _write_two_line_lrc(lrc, "[00:02:10]")
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_lrc(lrc) is not None
    track = win._timing_track
    track.page_plan = TrackPagePlan([TrackSection([TrackPage(1), TrackPage(1)])])
    mw.project_page_plan_to_legacy_fields(track, win._style)

    monkeypatch.setattr(mw, "fluent_choice", lambda *args, **kwargs: 2)
    _write_two_line_lrc(lrc, "[00:02:50]")

    assert _refresh_single_source(win, 0) is False
    assert track.lines[1].chars[0].start_ms == 2100
    assert [
        [page.line_count for page in section.pages]
        for section in track.page_plan.sections
    ] == [[1, 1]]


def test_manual_refresh_split_primary_keeps_group_filter(qapp, monkeypatch, tmp_path):
    """刷新分轴主字幕：只重读主分组的行，其他分组不会混进主轨道。"""
    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    win._timing_track.lines[0].layout_index = 2
    monkeypatch.setattr(
        mw,
        "fluent_question",
        lambda *args, **kwargs: pytest.fail("纯时间刷新不应要求确认"),
    )

    _save_grouped_sug(
        sug,
        [("a", "君", 1300, 1700), ("b", "酱", 2300, 2700)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    assert _refresh_single_source(win, 0)

    texts = [
        "".join(ch.text for ch in line.chars) for line in win._timing_track.lines
    ]
    assert texts == ["君"]
    assert win._timing_track.lines[0].chars[0].start_ms == 1300
    # 手动刷新按加载设置重生成段落/页面：行布局归零是既有语义（只保内容侧编辑）
    assert win._timing_track.lines[0].layout_index == 0
    # 主轴基线推进；同路径的 watch 基线不得被过滤解析污染（热重载仍按主轴口径比对）
    assert win._primary_source_baseline.lines[0].chars[0].start_ms == 1300
    watch_state = win._source_watch_runtime.state(win._subtitle_source_key(sug))
    assert watch_state is None or watch_state.baseline.lines[0].chars[0].start_ms != 1300


def test_manual_refresh_then_hot_reload_uses_advanced_baseline(
    qapp, monkeypatch, tmp_path
):
    """刷新推进基线后，文件再变化的热重载按新基线合并（不重复/不回退）。"""
    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    monkeypatch.setattr(
        mw,
        "fluent_question",
        lambda *args, **kwargs: pytest.fail("纯时间变化不应要求确认"),
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    _save_grouped_sug(
        sug,
        [("a", "君", 1300, 1700), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    assert _refresh_single_source(win, 0)
    assert win._timing_track.lines[0].chars[0].start_ms == 1300

    # 文件再次变化：热重载应从 1300 合并到 1500，而不是从过期的 1000 重放
    _save_grouped_sug(
        sug,
        [("a", "君", 1500, 1900), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    _reload_and_wait(qapp, win, win._subtitle_source_key(sug))
    assert win._timing_track.lines[0].chars[0].start_ms == 1500


def test_plain_sug_extra_keeps_role_on_new_line_after_manual_then_hot_reload(
    qapp, monkeypatch, tmp_path
):
    """旧工程整份副源手动刷新新增行，后续仅改时间时保留该行的手工角色。"""
    main, extra = tmp_path / "main.sug", tmp_path / "extra.sug"
    _save_timing_sug(main, [("主", 1000, 1500)])
    _save_timing_sug(extra, [("甲", 2000, 2500)])
    win = _make_window(qapp, monkeypatch)
    win._source_watcher.blockSignals(True)  # 明确控制手动刷新与热重载的顺序。
    assert win._apply_project_data({
        "subtitle_path": str(main),
        "extra_subtitle_sources": [{"name": "副歌", "path": str(extra)}],
    })
    assert _pump_until(qapp, lambda: not win._watch_sync_inflight)
    questions = []
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: questions.append(args) or False)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    _save_timing_sug(extra, [("甲", 2000, 2500), ("乙", 3000, 3500)])
    assert _refresh_single_source(win, 1)
    win._extra_sources[0].track.lines[1].chars[0].role_label = "应答"

    _save_timing_sug(extra, [("甲", 2000, 2500), ("乙", 3100, 3600)])
    _reload_and_wait(qapp, win, win._subtitle_source_key(extra))
    assert not questions
    char = win._extra_sources[0].track.lines[1].chars[0]
    assert (char.text, char.start_ms, char.role_label) == ("乙", 3100, "应答")


def test_manual_refresh_whole_sug_extra_uses_own_baseline_with_filtered_primary(
    qapp, monkeypatch, tmp_path
):
    """同一文件的主字幕只选了甲，整份副字幕中的乙也能迁移手工角色。"""
    sug = tmp_path / "song.sug"
    _save_grouped_sug(sug, [("a", "甲", 1000, 1400), ("b", "乙", 2000, 2400)], [])
    win = _make_window(qapp, monkeypatch)
    assert win._apply_project_data({
        "subtitle_path": str(sug),
        "subtitle_sug_axis_singer_ids": ["a"],
        "extra_subtitle_sources": [{"name": "整份", "path": str(sug)}],
    })
    win._extra_sources[0].track.lines[1].chars[0].role_label = "应答"
    assert _refresh_single_source(win, 1)
    char = win._extra_sources[0].track.lines[1].chars[0]
    assert (char.text, char.role_label) == ("乙", "应答")


def test_hot_reload_updates_plain_extra_on_grouped_sug(qapp, monkeypatch, tmp_path):
    """同路径挂整份（普通）副源时，分组文件的变化也要热重载到它。"""
    from krok_helper.subtitle_render.project.session import ExtraSubtitleSource

    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    plain_track = win._subtitle_source_loader.load_sug(sug, software_compensation_ms=0)
    win._extra_sources.append(
        ExtraSubtitleSource(name="整份", path=sug, track=plain_track)
    )
    win._extra_sources[0].track.display_timing.follow_main = False
    win._extra_sources[0].track.display_timing.overrides = {"timing_offset_ms": 320}
    win._sync_subtitle_source_watcher()
    monkeypatch.setattr(
        mw,
        "fluent_question",
        lambda *args, **kwargs: pytest.fail("纯时间变化不应要求确认"),
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    _save_grouped_sug(
        sug,
        [("a", "君", 1300, 1700), ("b", "酱", 2300, 2700)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    _reload_and_wait(qapp, win, win._subtitle_source_key(sug))

    plain = win._extra_sources[1]
    assert plain.sug_axis_singer_ids is None
    assert plain.track.lines[0].chars[0].start_ms == 1300
    assert plain.track.lines[1].chars[0].start_ms == 2300
    assert plain.track.display_timing.follow_main
    # 分轴副源仍按自己的口径更新
    assert win._extra_sources[0].track.lines[0].chars[0].start_ms == 2300
    timing = win._extra_sources[0].track.display_timing
    assert not timing.follow_main
    assert timing.overrides == {"timing_offset_ms": 320}


def test_replacing_plain_extra_with_sug_installs_all_outputs_at_that_position(qapp, monkeypatch, tmp_path):
    paths = [tmp_path / f"{name}.sug" for name in ("primary", "extra", "last")]
    for path in paths:
        _save_timing_sug(path, [("歌", 500, 900)])
    win = _make_window(qapp, monkeypatch)
    primary = win.load_from_sug(paths[0])
    assert win.add_sug_as_extra_source(paths[1])
    last = win.add_sug_as_extra_source(paths[2])
    grouped = tmp_path / "grouped.sug"
    win._replace_source_file(1, grouped)
    assert [s.path for s in win._extra_sources] == paths[1:]
    _save_grouped_sug(grouped, [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
                      [("主轴", ["a"], True), ("副轴", ["b"], False)])
    win._active_source_index = 1
    win._load_dropped_subtitle(grouped)
    assert win._timing_track is primary
    assert [s.path for s in win._extra_sources] == [grouped, grouped, paths[2]]
    assert [s.name for s in win._extra_sources] == ["主轴", "副轴", "last"]
    assert win._extra_sources[2].track is last
    assert win._active_source_index == 1


def test_axis_extra_source_cannot_replace_file(qapp, monkeypatch, tmp_path):
    """分组副轴绑定主字幕的 .sug：不能单独换文件；普通副源仍可换。"""
    from krok_helper.subtitle_render.project.session import ExtraSubtitleSource

    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    plain = tmp_path / "plain.sug"
    _save_timing_sug(plain, [("词", 500, 900)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    infos: list[str] = []
    monkeypatch.setattr(mw, "fluent_info", lambda *a, **k: infos.append(k.get("content")))

    win._replace_source_file(1, plain)

    source = win._extra_sources[0]
    assert source.path == sug
    assert source.sug_axis_singer_ids == frozenset({"b"})
    assert ["".join(ch.text for ch in line.chars) for line in source.track.lines] == ["酱"]
    assert infos, "分组副轴换文件应被拦截并提示"
    # 替换按钮对分组副轴禁用（下拉里第 1 项）
    win._refresh_source_ui()
    assert 1 not in win._lyrics_panel._replaceable_source_indices
    assert 0 in win._lyrics_panel._replaceable_source_indices

    # 普通（整份）副源不受限制，仍可换文件
    whole = win._subtitle_source_loader.load_sug(sug, software_compensation_ms=0)
    win._extra_sources.append(
        ExtraSubtitleSource(name="整份", path=sug, track=whole)
    )
    win._replace_source_file(2, plain)
    assert win._extra_sources[1].path == plain
    assert win._extra_sources[1].sug_axis_singer_ids is None


def _save_three_singer_sug(path: Path, groups: list[tuple[str, list[str], bool]]) -> None:
    """三歌手 SUG：a/b 各一行 + c 一行，分组计划由调用方指定。"""
    from strange_uta_game.backend.domain import AxisGroup

    singers = [
        Singer(id="a", name="主唱", color="#ff0000", is_default=True),
        Singer(id="b", name="和声", color="#00ff00"),
        Singer(id="c", name="助唱", color="#0000ff"),
    ]
    sentences = [
        Sentence(
            singer_id=singer_id,
            characters=[
                Character(
                    char=text,
                    check_count=1,
                    timestamps=[start_ms],
                    sentence_end_ts=end_ms,
                    is_sentence_end=True,
                    is_line_end=True,
                    singer_id=singer_id,
                )
            ],
        )
        for singer_id, text, start_ms, end_ms in [
            ("a", "君", 1000, 1400),
            ("b", "酱", 2000, 2400),
            ("c", "助", 3000, 3400),
        ]
    ]
    project = Project(singers=singers, sentences=sentences)
    # Simulate edits to the same SUG project, retaining persisted output IDs.
    project.id = path.stem
    project.active_track_id = project.primary_track_id = project.tracks[0].id = "main"
    project.set_axis_groups(
        [AxisGroup(id=name, name=name, singer_ids=ids, is_primary=primary) for name, ids, primary in groups]
    )
    SugProjectParser.save(project, str(path))


def test_hot_reload_group_membership_change_syncs_persisted_filters(
    qapp, monkeypatch, tmp_path
):
    """用户在 .sug 里调整分组后热重载：以文件的最新分组为准并同步持久化过滤。"""
    sug = tmp_path / "regrouped.sug"
    _save_three_singer_sug(sug, [("主轴", ["a"], True), ("副轴", ["b"], False)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    # 分组吸纳新行属于结构变化，可能弹「无法迁移」确认：一律接受
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: True)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    # 副轴吸纳歌手 c、主分组保持不变
    _save_three_singer_sug(sug, [("主轴", ["a"], True), ("副轴", ["b", "c"], False)])
    _reload_and_wait(qapp, win, win._subtitle_source_key(sug))

    extra = win._extra_sources[0]
    texts = ["".join(ch.text for ch in line.chars) for line in extra.track.lines]
    assert texts == ["酱", "助"]
    assert extra.sug_axis_singer_ids == frozenset({"b", "c"})
    assert win._project_document.subtitle_axis_singer_ids == frozenset({"a"})

    # 主分组换人：主轴过滤同步为最新集合，主轨道内容跟随
    _save_three_singer_sug(sug, [("主轴", ["a", "b"], True), ("副轴", ["c"], False)])
    _reload_and_wait(qapp, win, win._subtitle_source_key(sug))
    main_texts = [
        "".join(ch.text for ch in line.chars) for line in win._timing_track.lines
    ]
    assert main_texts == ["君", "酱"]
    assert win._project_document.subtitle_axis_singer_ids == frozenset({"a", "b"})
    assert ["".join(ch.text for ch in line.chars) for line in win._extra_sources[0].track.lines] == ["助"]
    assert win._extra_sources[0].sug_axis_singer_ids == frozenset({"c"})


def test_axis_extra_source_cannot_be_removed(qapp, monkeypatch, tmp_path):
    """分组副轴绑定主轴：移除按钮禁用、移除入口被拦截；普通副源不受影响。"""
    from krok_helper.subtitle_render.project.session import ExtraSubtitleSource

    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    whole = win._subtitle_source_loader.load_sug(sug, software_compensation_ms=0)
    win._extra_sources.append(
        ExtraSubtitleSource(name="整份", path=sug, track=whole)
    )
    # 普通副源的移除确认直接放行（offscreen 下真实对话框会挂起）
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: True)
    win._refresh_source_ui()
    removable = win._lyrics_panel._removable_source_indices
    assert 1 not in removable, "分组副轴不能单独移除"
    assert 2 in removable, "普通副源仍可移除"

    infos: list[str] = []
    monkeypatch.setattr(mw, "fluent_info", lambda *a, **k: infos.append(k.get("content")))
    win._on_source_remove_requested(1)
    assert len(win._extra_sources) == 2, "分组副轴移除应被拦截"
    assert infos

    win._on_source_remove_requested(2)
    assert [source.name for source in win._extra_sources] == ["副轴"]


def test_replacing_primary_removes_bound_axis_extras(qapp, monkeypatch, tmp_path):
    """主轴被替换：旧主轴的分组副轴一并移除，普通副源保留。"""
    from krok_helper.subtitle_render.project.session import ExtraSubtitleSource

    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    lrc = tmp_path / "new.lrc"
    lrc.write_text("[00:01:00]a[00:01:50]b[00:02:00]\n", encoding="utf-8-sig")
    win = _make_window(qapp, monkeypatch)
    assert win.load_or_reload_sug(sug) is not None
    whole = win._subtitle_source_loader.load_sug(sug, software_compensation_ms=0)
    win._extra_sources.append(
        ExtraSubtitleSource(name="整份", path=sug, track=whole)
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    # 换成 LRC：分组副轴随主轴移除，整份副源保留
    assert win.load_from_lrc(lrc) is not None
    assert [source.name for source in win._extra_sources] == ["整份"]
    assert win._extra_sources[0].sug_axis_singer_ids is None
    assert win._project_document.subtitle_axis_singer_ids is None

    # 换成另一个带分组的 SUG：旧分组副轴已清，只留新文件的分组副轴；
    # 用户独立添加的整份副源仍保留。
    other = tmp_path / "other.sug"
    _save_grouped_sug(
        other,
        [("a", "词", 500, 900), ("b", "曲", 1000, 1400)],
        [("新主轴", ["a"], True), ("新副轴", ["b"], False)],
    )
    assert win.load_from_sug(other) is not None
    axis_sources = [
        source for source in win._extra_sources if source.sug_axis_singer_ids is not None
    ]
    assert [source.name for source in axis_sources] == ["新副轴"]
    assert axis_sources[0].sug_axis_singer_ids == frozenset({"b"})
    assert win._project_document.subtitle_axis_singer_ids == frozenset({"a"})


def test_project_reopen_restores_axis_filters_from_snapshot(qapp, monkeypatch, tmp_path):
    """.yurika 快照里的主/副轴过滤在工程打开时按各自口径重建。"""
    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win = _make_window(qapp, monkeypatch)

    win._apply_project_data(
        {
            "subtitle_path": str(sug),
            "subtitle_sug_axis_singer_ids": ["a"],
            "subtitle_sug_axis_name": "主轴",
            "extra_subtitle_sources": [
                {"name": "副轴", "path": str(sug), "sug_axis_singer_ids": ["b"]}
            ],
        }
    )

    assert [
        "".join(ch.text for ch in line.chars) for line in win._timing_track.lines
    ] == ["君"]
    assert [source.name for source in win._extra_sources] == ["副轴"]
    assert [
        "".join(ch.text for ch in line.chars)
        for line in win._extra_sources[0].track.lines
    ] == ["酱"]
    assert win._extra_sources[0].sug_axis_singer_ids == frozenset({"b"})
    assert win._project_document.subtitle_axis_singer_ids == frozenset({"a"})
    # 主分组名随快照恢复：重开后下拉仍显示「主字幕（主轴）」。
    assert win._project_document.subtitle_axis_name == "主轴"
    combo = win._lyrics_panel._source_combo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "主字幕（主轴）", "副轴", "标题 1"
    ]


def test_hot_reload_preserves_project_singer_filters_on_ungrouped_sug(qapp, monkeypatch, tmp_path):
    """同一条 SUG 轴在工程里按歌手拆分后，改轴仍应分别更新两份字幕并保留手工角色。"""
    sug = tmp_path / "song.sug"
    _save_grouped_sug(sug, [("a", "甲", 1000, 1400), ("b", "乙", 2000, 2400)], [])
    win = _make_window(qapp, monkeypatch)
    assert win._apply_project_data({
        "subtitle_path": str(sug),
        "subtitle_sug_axis_singer_ids": ["a"],
        "subtitle_sug_axis_name": "主唱",
        "char_role_texts": [["甲"]],
        "char_role_labels": [["副歌"]],
        "extra_subtitle_sources": [
            {
                "name": "耳语",
                "path": str(sug),
                "sug_axis_singer_ids": ["b"],
                "char_role_texts": [["乙"]],
                "char_role_labels": [["应答"]],
            },
        ],
    })
    questions = []
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: questions.append(args) or False)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    _save_grouped_sug(sug, [("a", "甲", 1300, 1700), ("b", "乙", 2300, 2700)], [])
    _reload_and_wait(qapp, win, win._subtitle_source_key(sug))

    assert not questions
    assert [
        [(ch.text, ch.start_ms, ch.role_label) for line in track.lines for ch in line.chars]
        for track in win._all_tracks()
    ] == [[("甲", 1300, "副歌")], [("乙", 2300, "应答")]]
    saved = win._current_project_data()
    assert saved["subtitle_sug_axis_name"] == "主唱"
    assert saved["subtitle_sug_axis_singer_ids"] == ["a"]
    extra, = saved["extra_subtitle_sources"]
    assert extra["name"] == "耳语"
    assert extra["sug_axis_singer_ids"] == ["b"]

def test_project_reopen_legacy_snapshot_without_axis_name(qapp, monkeypatch, tmp_path):
    """旧工程快照只有轴过滤、没有分组名 key：重开不得显示「主字幕（None）」。"""
    sug = tmp_path / "grouped.sug"
    _save_grouped_sug(
        sug,
        [("a", "君", 1000, 1400), ("b", "酱", 2000, 2400)],
        [("主轴", ["a"], True), ("副轴", ["b"], False)],
    )
    win = _make_window(qapp, monkeypatch)

    win._apply_project_data(
        {
            "subtitle_path": str(sug),
            "subtitle_sug_axis_singer_ids": ["a"],
            "extra_subtitle_sources": [
                {"name": "副轴", "path": str(sug), "sug_axis_singer_ids": ["b"]}
            ],
        }
    )

    assert win._project_document.subtitle_axis_singer_ids == frozenset({"a"})
    assert win._project_document.subtitle_axis_name is None
    combo = win._lyrics_panel._source_combo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "主字幕", "副轴", "标题 1"
    ]


def test_workflow_handoff_same_path_merges_preserving_overlays(
    qapp, monkeypatch, tmp_path
):
    """第 4→5 步交接：同路径且文件已变化时走 watcher 同款增量合并。"""
    sug = tmp_path / "watched.sug"
    _save_timing_sug(sug, [("歌", 1000, 1800)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug) is not None
    line = win._timing_track.lines[0]
    line.layout_index = 3
    line.chars[0].role_label = "手工角色"
    # 哨兵：纯时间合并不得清空撤销历史（合并可能滚动更新栈顶 style 记录）
    win._undo_stack.append(("keep",))
    win._project_dirty = False
    notices: list[str] = []
    monkeypatch.setattr(
        mw.InfoBar, "success", lambda **kwargs: notices.append(kwargs["content"])
    )
    monkeypatch.setattr(
        mw,
        "fluent_question",
        lambda *args, **kwargs: pytest.fail("纯时间变化不应要求确认"),
    )

    _shift_sug_timing(sug, delta_ms=1300)
    returned = win.load_or_reload_sug(sug)

    assert returned is win._timing_track
    line = win._timing_track.lines[0]
    assert line.chars[0].start_ms == 2300
    assert line.end_ms == 3100
    assert line.layout_index == 3
    assert line.chars[0].role_label == "手工角色"
    assert ("keep",) in win._undo_stack
    assert win._project_dirty is True
    assert notices == ["已自动载入 watched.sug 的最新时间轴。"]


def test_workflow_handoff_same_path_unchanged_sug_is_noop(
    qapp, monkeypatch, tmp_path
):
    """第 4→5 步交接：同路径且内容未变时不重载、不清撤销栈、不标脏。"""
    sug = tmp_path / "watched.sug"
    _save_timing_sug(sug, [("歌", 1000, 1800)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug) is not None
    win._timing_track.lines[0].layout_index = 3
    undo_before = list(win._undo_stack)
    win._project_dirty = False
    notices: list[str] = []
    monkeypatch.setattr(
        mw.InfoBar, "success", lambda **kwargs: notices.append(kwargs["content"])
    )
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: notices.append(kwargs["content"]))

    returned = win.load_or_reload_sug(sug)

    assert returned is win._timing_track
    assert win._timing_track.lines[0].layout_index == 3
    assert win._undo_stack == undo_before
    assert win._project_dirty is False
    assert notices == []


def test_workflow_handoff_structural_conflict_declined_keeps_current(
    qapp, monkeypatch, tmp_path
):
    """结构冲突被拒绝：保留当前内容并记住 digest，重复交接不再打扰。"""
    sug = tmp_path / "watched.sug"
    _save_timing_sug(sug, [("歌", 1000, 1800), ("词", 2000, 2800)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug) is not None
    win._timing_track.lines[1].layout_index = 1
    win._project_dirty = False
    questions: list[object] = []
    monkeypatch.setattr(
        mw, "fluent_question", lambda *args, **kwargs: questions.append(args) or False
    )
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    # 新版本删掉了带本地覆盖的第 2 行 → 结构冲突
    _save_timing_sug(sug, [("歌", 2300, 3100)])
    returned = win.load_or_reload_sug(sug)

    assert returned is win._timing_track
    assert len(win._timing_track.lines) == 2
    assert win._timing_track.lines[0].chars[0].start_ms == 1000
    assert win._timing_track.lines[1].layout_index == 1
    assert win._project_dirty is False
    assert len(questions) == 1

    # 拒绝后 digest 已被记住：再次交接同一文件不再弹窗、不再重载
    returned = win.load_or_reload_sug(sug)
    assert returned is win._timing_track
    assert len(win._timing_track.lines) == 2
    assert len(questions) == 1


def test_workflow_handoff_structural_conflict_accepted_loads_new(
    qapp, monkeypatch, tmp_path
):
    """结构冲突被接受：载入新内容并清空撤销栈（结构已变化）。"""
    sug = tmp_path / "watched.sug"
    _save_timing_sug(sug, [("歌", 1000, 1800), ("词", 2000, 2800)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug) is not None
    win._timing_track.lines[1].layout_index = 1
    win._undo_stack.append(("keep",))
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: True)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    _save_timing_sug(sug, [("歌", 2300, 3100)])
    returned = win.load_or_reload_sug(sug)

    assert returned is win._timing_track
    assert len(win._timing_track.lines) == 1
    assert win._timing_track.lines[0].chars[0].start_ms == 2300
    assert win._timing_track.lines[0].end_ms == 3100
    assert win._undo_stack == []
    assert win._project_dirty is True


def test_workflow_handoff_different_path_full_reloads(
    qapp, monkeypatch, tmp_path
):
    """第 4→5 步交接：路径不同于当前主字幕源时回退整体重载。"""
    sug_a = tmp_path / "a.sug"
    sug_b = tmp_path / "b.sug"
    _save_timing_sug(sug_a, [("歌", 1000, 1800)])
    _save_timing_sug(sug_b, [("词", 3300, 4100)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug_a) is not None
    win._timing_track.lines[0].chars[0].role_label = "手工角色"
    win._undo_stack.append(("keep",))
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    returned = win.load_or_reload_sug(sug_b)

    assert returned is win._timing_track
    assert win._subtitle_path == sug_b
    assert win._timing_track.lines[0].chars[0].start_ms == 3300
    assert win._timing_track.lines[0].chars[0].role_label != "手工角色"
    assert win._undo_stack == []
    assert win._watch_primary_subtitle_source is True
    assert win._subtitle_source_key(sug_b) in win._source_watch_states
    assert win._subtitle_source_key(sug_a) not in win._source_watch_states


def test_has_project_conflicting_sug_requires_other_primary_source(
    qapp, monkeypatch, tmp_path
):
    """询问条件：已载入主字幕且不是同一文件才需要选择安置方式。"""
    sug_a = tmp_path / "a.sug"
    sug_b = tmp_path / "b.sug"
    _save_timing_sug(sug_a, [("歌", 1000, 1800)])
    _save_timing_sug(sug_b, [("词", 3300, 4100)])
    win = _make_window(qapp, monkeypatch)

    assert win.has_project_conflicting_sug(sug_a) is False

    assert win.load_from_sug(sug_a) is not None
    assert win.has_project_conflicting_sug(sug_a) is False
    assert win.has_project_conflicting_sug(sug_b) is True


def test_invalid_sug_never_replaces_or_hands_off_stale_tracks(qapp, monkeypatch, tmp_path):
    primary, extra = tmp_path / "main.sug", tmp_path / "extra.sug"
    _save_timing_sug(primary, [("歌", 1000, 1800)])
    _save_timing_sug(extra, [("词", 3300, 4100)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(primary)
    assert win.add_sug_as_extra_source(extra)
    current = win._all_tracks()
    win._project_dirty = True
    failures = []
    monkeypatch.setattr(win, "_show_error_info_bar", lambda *a, **kw: failures.append(a))
    monkeypatch.setattr(win, "_confirm_discard_changes", lambda: pytest.fail("源无效不应清空工程"))
    for path in (primary, extra):
        path.write_text('{"tracks": [', encoding="utf-8")
    assert win.new_project_from_sug(extra) is None
    assert win.load_or_reload_sug(primary) is None
    assert win.add_sug_as_extra_source(extra) is None
    assert len(failures) == 2
    assert win._project_dirty
    assert win._subtitle_path == primary
    assert win._all_tracks() == current
    _save_timing_sug(primary, [("歌", 2200, 2900)])
    assert win.load_or_reload_sug(primary).lines[0].chars[0].start_ms == 2200


def test_reopen_rejects_broken_or_removed_sug_sources_before_clearing_project(qapp, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.project.store import save_render_project

    path, current = tmp_path / "grouped.sug", tmp_path / "current.sug"
    saved = tmp_path / "saved.yurika"
    _save_grouped_sug(path, [("a", "歌", 1000, 1200), ("b", "词", 1500, 2000)],
                      [("原文", ["a"], True), ("应答", ["b"], False)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(path)
    save_render_project(saved, win._current_project_data())
    _save_timing_sug(current, [("字", 1000, 2000)])
    previous = win.load_from_sug(current)
    generation = win._project_generation
    errors, questions = [], []
    monkeypatch.setattr(mw, "fluent_error", lambda *args, **kw: errors.append(args[2]))
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kw: questions.append(args[2]) or False)
    path.write_text('{"tracks":[]}', encoding="utf-8")
    assert not win._open_project_path(saved, confirm_discard=False)
    assert errors and not questions
    _save_grouped_sug(path, [("a", "歌", 1000, 1200)], [("原文", ["a"], True)])
    assert not win._open_project_path(saved, confirm_discard=False)
    assert len(questions) == 1 and "应答" in questions[0]
    assert win._project_generation == generation
    assert win._subtitle_path == current
    assert win._timing_track is previous


def test_new_project_from_sug_prompts_save_then_loads_fresh(
    qapp, monkeypatch, tmp_path
):
    """新建项目安置：先走未保存确认，确认后新建工程并载入该 SUG 为主字幕。"""
    sug_a = tmp_path / "a.sug"
    sug_b = tmp_path / "b.sug"
    _save_timing_sug(sug_a, [("歌", 1000, 1800)])
    _save_timing_sug(sug_b, [("词", 3300, 4100)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug_a) is not None
    win._timing_track.lines[0].layout_index = 3
    win._undo_stack.append(("keep",))
    win._project_dirty = True
    choices: list[object] = []
    monkeypatch.setattr(
        mw, "fluent_choice", lambda *args, **kwargs: choices.append(args[1]) or 0
    )

    def fake_save() -> bool:
        choices.append(("save",))
        win._project_dirty = False
        return True

    monkeypatch.setattr(win, "_save_project", fake_save)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)

    returned = win.new_project_from_sug(sug_b)

    assert returned is win._timing_track
    assert "未保存的改动" in choices
    assert ("save",) in choices
    assert win._subtitle_path == sug_b
    assert win._timing_track.lines[0].chars[0].start_ms == 3300
    # 新工程：旧主字幕的本地编辑与撤销历史一并作废
    assert win._timing_track.lines[0].layout_index != 3
    assert ("keep",) not in win._undo_stack
    assert win._project_dirty is True


def test_new_project_from_sug_cancelled_keeps_current(qapp, monkeypatch, tmp_path):
    """新建项目安置：未保存确认选择取消时中止，当前工程保持不变。"""
    sug_a = tmp_path / "a.sug"
    sug_b = tmp_path / "b.sug"
    _save_timing_sug(sug_a, [("歌", 1000, 1800)])
    _save_timing_sug(sug_b, [("词", 3300, 4100)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug_a) is not None
    win._project_dirty = True
    monkeypatch.setattr(mw, "fluent_choice", lambda *args, **kwargs: 2)

    returned = win.new_project_from_sug(sug_b)

    assert returned is None
    assert win._subtitle_path == sug_a
    assert win._timing_track.lines[0].chars[0].start_ms == 1000
    assert win._project_dirty is True


def test_add_sug_as_extra_source_appends_track(qapp, monkeypatch, tmp_path):
    """新建字幕轨道安置：SUG 作为副字幕源加入，主字幕与工程上下文保留。"""
    sug_a = tmp_path / "a.sug"
    sug_b = tmp_path / "b.sug"
    _save_timing_sug(sug_a, [("歌", 1000, 1800)])
    _save_timing_sug(sug_b, [("词", 3300, 4100)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug_a) is not None
    win._project_dirty = False

    returned = win.add_sug_as_extra_source(sug_b)

    assert returned is not None
    assert [source.name for source in win._extra_sources] == ["b"]
    assert win._extra_sources[0].path == sug_b
    assert [
        "".join(ch.text for ch in line.chars)
        for line in win._extra_sources[0].track.lines
    ] == ["词"]
    # 主字幕不受影响
    assert win._subtitle_path == sug_a
    assert win._timing_track.lines[0].chars[0].start_ms == 1000
    assert win._active_source_index == 1
    assert win._project_dirty is True


def test_add_sug_as_extra_source_replaces_same_path(qapp, monkeypatch, tmp_path):
    """新建字幕轨道安置：同路径副源整体替换，不产生重复源。"""
    sug_a = tmp_path / "a.sug"
    sug_b = tmp_path / "b.sug"
    _save_timing_sug(sug_a, [("歌", 1000, 1800)])
    _save_timing_sug(sug_b, [("词", 3300, 4100)])
    win = _make_window(qapp, monkeypatch)
    assert win.load_from_sug(sug_a) is not None
    assert win.add_sug_as_extra_source(sug_b) is not None

    _save_timing_sug(sug_b, [("新", 500, 900)])
    returned = win.add_sug_as_extra_source(sug_b)

    assert returned is not None
    assert len(win._extra_sources) == 1
    assert [
        "".join(ch.text for ch in line.chars)
        for line in win._extra_sources[0].track.lines
    ] == ["新"]


def test_add_sug_as_extra_source_without_primary_is_rejected(
    qapp, monkeypatch, tmp_path
):
    """新建字幕轨道安置：没有主字幕时拒绝并提示（正常交接不会走到这里）。"""
    sug = tmp_path / "solo.sug"
    _save_timing_sug(sug, [("歌", 1000, 1800)])
    win = _make_window(qapp, monkeypatch)
    infos: list[tuple[str, str]] = []
    monkeypatch.setattr(
        mw, "fluent_info", lambda parent, title, content: infos.append((title, content))
    )

    returned = win.add_sug_as_extra_source(sug)

    assert returned is None
    assert win._extra_sources == []
    assert infos == [("无法新建字幕轨道", "当前项目没有主字幕，请先导入主字幕。")]


def test_in_memory_sug_handoff_does_not_enable_file_watching(
    qapp, monkeypatch, tmp_path
):
    singer = Singer(id="main", name="主唱", color="#ff0000", is_default=True)
    project = Project(
        singers=[singer],
        sentences=[
            Sentence(
                singer_id=singer.id,
                characters=[
                    Character(
                        char="歌",
                        check_count=1,
                        timestamps=[1000],
                        singer_id=singer.id,
                    )
                ],
            )
        ],
    )
    source_path = tmp_path / "workflow.sug"
    # SUG keeps portable settings beside argv[0].  Point that probe at this
    # test's writable sandbox instead of the installed Python directory.
    monkeypatch.setattr(
        sys,
        "argv",
        [str(tmp_path / "pytest.exe"), *sys.argv[1:]],
    )
    monkeypatch.setattr(
        mw.SubtitleRenderWindow,
        "_resolve_unresolved_resource_labels",
        lambda self, *_args, **_kwargs: None,
    )
    win = _make_window(qapp, monkeypatch)

    track = win.load_from_sug_project(
        project,
        source_path,
        nicokara_tags={
            "title": "联动曲名",
            "artist": "联动歌手",
            "tagging_by": "打轴者",
            "custom": ["@Emoji=主唱"],
        },
    )
    assert track is not None
    assert track.meta.title == "联动曲名"
    assert track.meta.artist == "联动歌手"
    assert track.meta.tagging_by == "打轴者"
    assert track.meta.custom == ["@Emoji=主唱"]
    assert track.page_plan is not None
    assert track.loading_settings_mode == "global"
    assert any(
        row.kind == "section_marker"
        for row in win._lyrics_panel._presentation_rows
    )

    assert win._watch_primary_subtitle_source is False
    assert win._subtitle_source_key(source_path) not in win._source_watch_states
    assert str(source_path.resolve()) not in win._source_watcher.files()


def test_external_lrc_filesystem_watcher_detects_change(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    monkeypatch.setattr(
        mw,
        "fluent_question",
        lambda *args, **kwargs: pytest.fail("纯时间变化不应要求确认"),
    )
    lrc = tmp_path / "watch-event.lrc"
    lrc.write_text(
        "[00:01:00]a[00:01:50]b[00:02:00]\n",
        encoding="utf-8-sig",
    )
    assert win.load_from_lrc(lrc) is not None
    # 监视路径由后台探测 + 回调提交（磁盘检查已离线程），等它们落地。
    watch_deadline = time.monotonic() + 3.0
    while (
        str(lrc.resolve()) not in win._source_watcher.files()
        and time.monotonic() < watch_deadline
    ):
        qapp.processEvents()
        time.sleep(0.01)
    assert str(lrc.resolve()) in win._source_watcher.files()

    lrc.write_text(
        "[00:04:00]a[00:04:50]b[00:05:00]\n",
        encoding="utf-8-sig",
    )
    deadline = time.monotonic() + 3.0
    while win._timing_track.lines[0].chars[0].start_ms != 4000:
        qapp.processEvents()
        if time.monotonic() >= deadline:
            break
        QTest.qWait(50)

    assert win._timing_track.lines[0].chars[0].start_ms == 4000


def test_source_watch_runtime_defers_pending_reload_while_suspended(qapp):
    suspended = [True]
    runtime = SubtitleSourceWatchRuntime(
        reload_suspended=lambda: suspended[0],
    )
    ready: list[bool] = []
    runtime.pendingReady.connect(lambda: ready.append(True))

    runtime.queue("source-key")
    assert runtime.pending_keys == {"source-key"}
    assert not runtime.timer.isActive()

    suspended[0] = False
    runtime.start_pending(0)
    QTest.qWait(1)
    qapp.processEvents()

    assert ready == [True]
    assert runtime.take_pending() == ("source-key",)
    assert runtime.pending_keys == set()
    runtime.shutdown()


def test_source_watch_runtime_owns_missing_and_duplicate_file_state(qapp, tmp_path):
    path = tmp_path / "watched.lrc"
    path.write_text("unchanged", encoding="utf-8")
    baseline = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("a", 1000)], end_ms=1500)]
    )
    runtime = SubtitleSourceWatchRuntime()
    key = runtime.register_baseline(path, baseline)
    _settle_watch_digest(runtime)

    duplicate = _runtime_reload(runtime, key, lambda _path: pytest.fail("duplicate must not parse"))
    assert duplicate is not None
    assert duplicate.disposition == SourceReloadDisposition.DUPLICATE

    path.unlink()
    first_missing = _runtime_reload(runtime, key, lambda _path: baseline)
    second_missing = _runtime_reload(runtime, key, lambda _path: baseline)
    assert first_missing is not None and first_missing.notify is True
    assert second_missing is not None and second_missing.notify is False
    assert first_missing.disposition == SourceReloadDisposition.MISSING
    runtime.shutdown()


def test_source_watch_runtime_owns_retry_and_baseline_acceptance(qapp, tmp_path):
    path = tmp_path / "watched.lrc"
    path.write_text("before", encoding="utf-8")
    baseline = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("a", 1000)], end_ms=1500)]
    )
    candidate = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("a", 2000)], end_ms=2500)]
    )
    runtime = SubtitleSourceWatchRuntime()
    key = runtime.register_baseline(path, baseline)
    _settle_watch_digest(runtime)
    path.write_text("after", encoding="utf-8")

    def fail_partial_load(_path):
        raise OSError("partial")

    retrying = _runtime_reload(runtime, key, fail_partial_load)
    assert retrying is not None
    assert retrying.disposition == SourceReloadDisposition.RETRYING
    assert key in runtime.pending_keys
    runtime.pending_keys.clear()
    runtime.timer.stop()

    ready = _runtime_reload(runtime, key, lambda _path: candidate)
    assert ready is not None
    assert ready.disposition == SourceReloadDisposition.READY
    assert runtime.state(key).baseline == baseline

    runtime.ignore_prepared(ready)
    assert runtime.state(key).baseline == baseline
    duplicate = _runtime_reload(
        runtime,
        key,
        lambda _path: pytest.fail("ignored revision is acknowledged"),
    )
    assert duplicate is not None
    assert duplicate.disposition == SourceReloadDisposition.DUPLICATE

    path.write_text("after-again", encoding="utf-8")
    accepted = _runtime_reload(runtime, key, lambda _path: candidate)
    assert accepted is not None
    assert accepted.disposition == SourceReloadDisposition.READY
    runtime.accept_prepared(accepted)
    assert runtime.state(key).baseline == candidate
    assert runtime.state(key).baseline is not candidate

    path.write_text("always-partial", encoding="utf-8")
    dispositions = []
    for _attempt in range(6):
        failed = _runtime_reload(runtime, key, fail_partial_load)
        assert failed is not None
        dispositions.append(failed.disposition)
        runtime.pending_keys.clear()
        runtime.timer.stop()
    assert dispositions == [
        SourceReloadDisposition.RETRYING,
        SourceReloadDisposition.RETRYING,
        SourceReloadDisposition.RETRYING,
        SourceReloadDisposition.RETRYING,
        SourceReloadDisposition.RETRYING,
        SourceReloadDisposition.FAILED,
    ]
    runtime.shutdown()


def test_load_subtitle_populates_lyrics_panel(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    assert not win._lyrics_panel.is_populated()

    lrc = tmp_path / "lyrics.lrc"
    lrc.write_bytes(
        b"\xef\xbb\xbf"
        + (
            "[00:01:00]あ[00:01:50]\r\n"
            "[00:02:00]い[00:02:50]う[00:03:00]\r\n"
            "\r\n"
            "[00:04:00]え[00:04:50]\r\n"
            "\r\n"
            "@Title=Demo\r\n"
        ).encode("utf-8")
    )

    track = win.load_from_lrc(lrc)
    assert track is not None
    assert ["".join(char.text for char in line.chars) for line in track.lines] == [
        "あ",
        "いう",
        "",
        "え",
    ]
    assert win._lyrics_panel.is_populated()

    table = win._lyrics_panel.table_widget
    lyric_rows = [
        row
        for row, presentation in enumerate(win._lyrics_panel._presentation_rows)
        if presentation.kind == "lyric"
    ]
    # body 保留 4 行（含中间空行）；显示表把空行折成段落 / 分页标记。
    assert len(lyric_rows) == 3
    assert table.item(lyric_rows[0], COL_CONTENT).text() == "あ"
    assert table.item(lyric_rows[1], COL_CONTENT).text() == "いう"
    assert table.item(lyric_rows[2], COL_CONTENT).text() == "え"


# ---------------------------------------------------------------------------
# A2 / A3 视频 / 音频加载
# ---------------------------------------------------------------------------


def test_load_video_populates_preview_panel(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "bg.mp4",
        duration=120.5,
        video_streams=1,
        audio_streams=1,
        subtitle_streams=0,
        sample_rate=48000,
        channels=2,
        video_width=1920,
        video_height=1080,
        video_fps=59.94,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: fake_info)

    assert not win._preview_panel.is_populated()
    result = win.load_video(tmp_path / "bg.mp4")
    assert result is fake_info
    assert win.video_info is fake_info
    assert win._video_path == tmp_path / "bg.mp4"
    assert win._preview_panel.is_populated()
    assert win._preview_panel.canvas.has_video_source
    assert win._preview_panel.canvas._duration_ms == 120_500


@pytest.mark.parametrize(
    ("width", "height"),
    [(1920, 1080), (1440, 1080), (1080, 1920), (2560, 1080)],
)
def test_preview_window_follows_non_16_9_video_without_padding(
    qapp, monkeypatch, tmp_path, width, height
):
    """导入非 16:9 视频后，预览窗口按视频比例换形，画面不再被补成 16:9。"""
    win = _make_window(qapp, monkeypatch)
    win.resize(1600, 900)
    win.show()
    fake_info = MediaInfo(
        path=tmp_path / "bg.mp4",
        duration=10.0,
        video_streams=1,
        audio_streams=0,
        subtitle_streams=0,
        video_width=width,
        video_height=height,
        video_fps=60.0,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: fake_info)
    win._show_preview_window()
    qapp.processEvents()

    win.load_video(tmp_path / "bg.mp4")
    qapp.processEvents()

    # 导出画布 = 视频原始分辨率
    assert (win._export_width_spin.value(), win._export_height_spin.value()) == (
        width,
        height,
    )
    assert (
        win._preview_panel.canvas._output_width,
        win._preview_panel.canvas._output_height,
    ) == (width, height)

    # 预览画面填满预览框（没有黑边），且窗口本身就是视频比例
    frame = win._preview_window._preview_frame
    panel = win._preview_panel
    assert frame.size() == panel.size()
    assert panel.width() / panel.height() == pytest.approx(width / height, rel=0.02)
    video_area_height = win._preview_window.height() - (
        win._preview_window._TITLE_BAR_HEIGHT
    )
    assert win._preview_window.width() / video_area_height == pytest.approx(
        width / height, rel=0.02
    )
    win.close()


def test_load_video_with_missing_test_file_does_not_start_video_player(qapp, monkeypatch, tmp_path):
    """A7 稳定性：probe 已 mock 时，假路径不应启动 Qt Multimedia 后台线程。"""
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "bg.mp4",
        duration=10.0,
        video_streams=1,
        audio_streams=0,
        subtitle_streams=0,
        video_width=1280,
        video_height=720,
        video_fps=30.0,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: fake_info)

    result = win.load_video(tmp_path / "bg.mp4")

    assert result is fake_info
    assert win._preview_panel.canvas.has_video_source
    assert win._preview_panel.canvas._video_player is None


def test_transport_playback_state_syncs_to_preview_canvas(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)

    win._transport_bar.play()
    assert win._preview_panel.canvas._video_playing is True
    win._transport_bar.pause()

    assert win._preview_panel.canvas._video_playing is False


def test_load_video_rejects_audio_only_file(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "song.flac",
        duration=180,
        video_streams=0,
        audio_streams=1,
        subtitle_streams=0,
        sample_rate=44100,
        channels=2,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: fake_info)

    result = win.load_video(tmp_path / "song.flac")
    assert result is None
    assert win.video_info is None
    assert not win._preview_panel.is_populated()


def test_load_audio_via_api_sets_audio_info(qapp, monkeypatch, tmp_path):
    """load_audio 公开 API 仍可用——给将来高级用户 / A10 嵌入工作流喂独立音频。

    UI 当前不暴露此入口（音频从视频自动取），但 API 必须保持 round-trip。
    """
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "song.wav",
        duration=200.0,
        video_streams=0,
        audio_streams=1,
        subtitle_streams=0,
        sample_rate=44100,
        channels=2,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: fake_info)

    result = win.load_audio(tmp_path / "song.wav")
    assert result is fake_info
    assert win.audio_info is fake_info
    assert win._audio_path == tmp_path / "song.wav"


def test_load_audio_rejects_video_with_no_audio(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "silent.mp4",
        duration=60,
        video_streams=1,
        audio_streams=0,
        subtitle_streams=0,
        video_width=1920,
        video_height=1080,
        video_fps=30.0,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: fake_info)

    result = win.load_audio(tmp_path / "silent.mp4")
    assert result is None
    assert win.audio_info is None


def test_load_video_with_precomputed_info_skips_probe(qapp, monkeypatch, tmp_path):
    """工作流交接路径：传入预探测结果时不再起内部 ffprobe。"""
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "bg.mp4",
        duration=12.0,
        video_streams=1,
        audio_streams=1,
        subtitle_streams=0,
        video_width=1280,
        video_height=720,
        video_fps=60.0,
    )

    def _fail(probe, path):  # pragma: no cover — 内部探测被调用即失败
        raise AssertionError("预探测路径不应再调用 probe_media")

    monkeypatch.setattr(mw, "probe_media", _fail)

    result = win.load_video(tmp_path / "bg.mp4", info=fake_info)

    assert result is fake_info
    assert win.video_info is fake_info
    assert win._video_path == tmp_path / "bg.mp4"


def test_load_audio_with_precomputed_info_skips_probe(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "song.flac",
        duration=200.0,
        video_streams=0,
        audio_streams=1,
        subtitle_streams=0,
        sample_rate=44100,
        channels=2,
    )

    def _fail(probe, path):  # pragma: no cover — 内部探测被调用即失败
        raise AssertionError("预探测路径不应再调用 probe_media")

    monkeypatch.setattr(mw, "probe_media", _fail)

    result = win.load_audio(tmp_path / "song.flac", info=fake_info)

    assert result is fake_info
    assert win.audio_info is fake_info


def test_load_media_async_probes_in_background_then_loads(
    qapp, monkeypatch, tmp_path
):
    """「进入下一步」交接：探测在后台线程完成，UI 线程只做加载，且只探测一次。"""
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "bg.mp4",
        duration=12.0,
        video_streams=1,
        audio_streams=1,
        subtitle_streams=0,
        video_width=1280,
        video_height=720,
        video_fps=60.0,
    )
    probe_calls: list[Path] = []
    monkeypatch.setattr(
        mw, "probe_media", lambda probe, path: probe_calls.append(path) or fake_info
    )

    win.load_media_async(tmp_path / "bg.mp4", as_video=True)
    deadline = time.monotonic() + 5.0
    while win.video_info is not fake_info and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert win.video_info is fake_info
    assert win._video_path == tmp_path / "bg.mp4"
    # 后台探测一次，load_video 拿预探测结果不再探测。
    assert probe_calls == [tmp_path / "bg.mp4"]


def test_load_media_async_probe_failure_falls_back_to_sync_load(
    qapp, monkeypatch, tmp_path
):
    """后台探测失败时回退同步加载，沿用 _probe 的错误弹窗语义。"""
    win = _make_window(qapp, monkeypatch)

    def _boom(probe, path):
        raise RuntimeError("probe failed")

    monkeypatch.setattr(mw, "probe_media", _boom)
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        mw, "fluent_error", lambda parent, title, content: errors.append((title, content))
    )

    win.load_media_async(tmp_path / "bg.mp4", as_video=True)
    deadline = time.monotonic() + 5.0
    while not errors and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert win.video_info is None
    assert errors and errors[0][0] == "加载视频失败"


def test_load_video_auto_loads_audio_from_same_file(qapp, monkeypatch, tmp_path):
    """新增 A7 后行为：视频含音频流时，load_video 自动把视频路径喂给 TransportBar。"""
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "bg.mp4",
        duration=60,
        video_streams=1,
        audio_streams=1,
        subtitle_streams=0,
        sample_rate=48000,
        channels=2,
        video_width=1920,
        video_height=1080,
        video_fps=60.0,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: fake_info)

    win.load_video(tmp_path / "bg.mp4")
    # audio_path / audio_info 应该同步指向视频文件
    assert win._audio_path == tmp_path / "bg.mp4"
    assert win.audio_info is fake_info


def test_load_video_without_audio_stream_keeps_audio_unset(qapp, monkeypatch, tmp_path):
    """视频无音频流时不应错误地把视频路径设为 audio_source。"""
    win = _make_window(qapp, monkeypatch)
    fake_info = MediaInfo(
        path=tmp_path / "silent.mp4",
        duration=60,
        video_streams=1,
        audio_streams=0,
        subtitle_streams=0,
        video_width=1280,
        video_height=720,
        video_fps=30.0,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: fake_info)

    win.load_video(tmp_path / "silent.mp4")
    assert win._audio_path is None
    assert win.audio_info is None


def test_static_sequence_and_solid_backgrounds_populate_preview(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    image = tmp_path / "frame_0000.png"
    frame = QImage(64, 36, QImage.Format.Format_RGB32)
    frame.fill(QColor("#123456"))
    assert frame.save(str(image))

    assert win.load_background_image(image) is True
    assert win._background_source.kind == "image"
    assert win._preview_panel.is_populated()

    assert win.load_background_sequence(image, 24) is True
    assert win._background_source.kind == "image_sequence"
    assert win._background_source.path.endswith("frame_%04d.png")
    assert win._background_source.source_fps == 24
    assert win._background_source.sequence_start_number == 0

    win.set_solid_background("#654321")
    assert win._background_source.kind == "solid"
    assert win._background_source.color == "#654321"


def test_player_scene_leaves_backdrop_unchanged_through_undo(qapp, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.domain.background import MOTION_KINDS, SCENERY_COLORS, BackgroundMotion

    win = _make_window(qapp, monkeypatch)
    board = win._property_panel._visualizer_board
    empty = win._background_source
    board._pick_player("reel")
    assert win._background_source == empty
    win._undo_edit()
    assert win._background_source == empty
    win.set_solid_background("#812345")
    page = board.backdrop
    assert {page.motion.itemData(i) for i in range(page.motion.count())} == set(MOTION_KINDS)
    assert {page.scenery.itemData(i) for i in range(page.scenery.count())} == {"none", *SCENERY_COLORS}
    page.scenery.setCurrentIndex(page.scenery.findData("cosmos"))
    page.motion.setCurrentIndex(page.motion.findData("rain"))
    page.speed.setValue(75)
    original = win._background_source
    assert original.motion == BackgroundMotion("rain", speed=75, scenery="cosmos")
    assert original.color == "#812345"
    count = len(win._undo_stack)
    board._pick_player("arcade")
    assert len(win._undo_stack) == count + 1
    player = win._project_document.audio_visualizer
    assert player.enabled and player.elements.cover.shape == "arcade"
    assert win._background_source == original
    win._undo_edit()
    assert win._background_source == original and win._project_document.audio_visualizer is None
    page.scenery.setCurrentIndex(page.scenery.findData("autumn"))
    win._redo_edit()
    assert win._project_document.audio_visualizer == player
    assert win._background_source.motion == BackgroundMotion("rain", speed=75, scenery="autumn")
    page.motion.setCurrentIndex(page.motion.findData("none"))
    assert not page.density.isVisibleTo(page) and page.scenery.currentData() == "autumn"
    assert win._project_document.audio_visualizer == player
    gif = tmp_path / "art.gif"
    gif.write_bytes((Path(__file__).parent / "data/guide_anim_3frames.gif").read_bytes())
    assert win.load_background_image(gif)
    image = win._background_source
    board._pick_player("fan")
    assert image.is_gif and win._background_source == image
    win._undo_edit()
    assert win._background_source == image and page.scenery.currentData() == "autumn"


def test_gif_and_motion_survive_seek_source_changes_and_project_reload(qapp, monkeypatch, tmp_path):
    from PyQt6.QtTest import QTest
    from krok_helper.subtitle_render.domain.background import BackgroundMotion
    from krok_helper.subtitle_render.project.store import background_payload

    win = _make_window(qapp, monkeypatch)
    page = win._property_panel._visualizer_board.backdrop
    page.scenery.setCurrentIndex(page.scenery.findData("hanami"))
    assert page.motion.currentData() == "none" and not page.speed.isVisibleTo(page)
    assert win._preview_panel._canvas._scene_visualizer()["background_motion"]["landscape"]
    page.motion.setCurrentIndex(page.motion.findData("sakura"))
    page.speed.setValue(65)
    page.density.setValue(150)
    source = win._background_source
    assert source.motion == BackgroundMotion("sakura", 150, 65, "hanami") and source.color == "#fff4e5"
    path = tmp_path / "花.GIF"
    path.write_bytes((Path(__file__).parent / "data/guide_anim_3frames.gif").read_bytes())
    assert win.load_background_image(path)
    assert win._background_source.is_gif and win._background_source.motion == source.motion
    canvas = win._preview_panel._canvas
    assert canvas._track is None and canvas._scene_visualizer() is None
    assert not page.options.isHidden() and not page.notice.isHidden()
    assert page.motion.currentData() == "none"
    page.motion.setCurrentIndex(page.motion.findData("snow"))
    page.speed.setValue(145)
    assert win._background_source.motion == source.motion
    assert canvas._scene_visualizer()["background_motion"]["kind"] == "snow"
    assert not canvas._scene_visualizer()["background_motion"]["landscape"]
    controls = win._property_panel._background_page_builder.placement_controls
    controls["opacity_pct"].setValue(45)
    controls["scale_pct"].setValue(80)
    if not canvas.uses_skia_quick_preview:
        for ms, color in [(299, "#0000ff"), (300, "#ff0000"), (100, "#00ff00")]:
            canvas.set_time(ms)
            for _ in range(100):
                if canvas._gif._index == ms % 300 // 100:
                    break
                QTest.qWait(10)
            assert canvas._image_item.pixmap().toImage().pixelColor(0, 0).name() == color
    effects = {"rotation_deg": -28, "blur_px": 9, "frost_pct": 40,
               "bloom_pct": 48, "grain_pct": 26, "light_leak_pct": 40,
               "breath_pct": 12, "drift_pct": 10, "light_flow_pct": 160,
               "brightness_pct": 12, "contrast_pct": 98, "saturation_pct": 37, "vignette_pct": 52,
               "overlay_pct": 30, "gradient_pct": 58, "gradient_range_pct": 47}
    for key, value in effects.items():
        controls[key].setValue(value)
    builder = win._property_panel._background_page_builder
    builder.image_colors["gradient_color"].colorEntered.emit("#785aba")
    builder.gradient_direction.setCurrentIndex(builder.gradient_direction.findData("up"))
    edited = win._current_project_data()["background"]
    payload = background_payload(kind="image", path=path, motion=source.motion, color=source.color)
    win._property_panel._background_page_builder.clear.click()
    assert win._background_source.motion.kind == "none"
    win._load_background_payload(edited)
    assert win._background_source.active_motion == BackgroundMotion("snow", speed=145)
    assert controls["opacity_pct"].value() == 45 and controls["scale_pct"].value() == 80
    assert {key: controls[key].value() for key in effects} == effects
    assert builder.gradient_direction.currentData() == "up"
    assert builder.image_colors["gradient_color"].color.lower() == "#785aba"
    assert canvas._background_source == win._background_source
    assert page.motion.currentData() == "snow" and page.speed.value() == 145
    builder.image_presets.buttons["dream"].click()
    styled = win._background_source
    assert styled.is_gif and styled.active_motion == BackgroundMotion("snow", speed=145)
    assert styled.image_placement.preset_key == "dream" and styled.image_placement.rotation_deg == -28
    assert styled.image_placement.light_flow_pct == 160 and styled.image_placement.bloom_pct > 0
    saved = win._current_project_data()["background"]
    builder.image_presets.buttons["original"].click()
    win._load_background_payload(saved)
    assert win._background_source == canvas._background_source == styled
    assert builder.image_presets.buttons["dream"].isChecked()
    win._load_background_payload(payload)
    assert controls["opacity_pct"].value() == controls["scale_pct"].value() == 100
    assert all(controls[key].value() == getattr(source.image_placement, key) for key in effects)
    assert builder.gradient_direction.currentData() == "down"
    assert builder.image_colors["gradient_color"].color == "#000000"
    assert win._background_source.motion == source.motion and page.scenery.currentData() == "hanami"
    assert page.motion.currentData() == "none"
    assert canvas._scene_visualizer() is None
    monkeypatch.setattr(mw, "_select_color", lambda *_: mw.QColor())
    page.switch.click()
    assert win._background_source.is_gif and not page.options.isHidden()
    monkeypatch.setattr(mw, "_select_color", lambda initial, *_: initial)
    page.switch.click()
    assert win._background_source == source and page.notice.isHidden()
    assert page.speed.value() == 65 and page.density.value() == 150
    assert canvas._scene_visualizer()["background_motion"]["kind"] == "sakura"
    win._load_background_payload({"kind": "solid"})
    assert page.motion.currentData() == "none" and not page.speed.isVisibleTo(page)


def test_load_background_sequence_keeps_fractional_fps(qapp, monkeypatch, tmp_path):
    from krok_helper.subtitle_render.domain.background import background_sequence_frame_path

    win = _make_window(qapp, monkeypatch)
    image = tmp_path / "frame_0000.png"
    frame = QImage(64, 36, QImage.Format.Format_RGB32)
    frame.fill(QColor("#123456"))
    assert frame.save(str(image))

    assert win.load_background_sequence(image, 0.5) is True
    assert win._background_source.source_fps == 0.5
    assert background_sequence_frame_path(win._background_source, 2000) == image
    data = win._current_project_data()["background"]
    assert "sequence_frame_count" not in data
    second = tmp_path / "frame_0001.png"
    assert frame.save(str(second))
    win._load_background_payload(data)
    assert background_sequence_frame_path(win._background_source, 2000) == second
    assert background_sequence_frame_path(win._background_source, 4000) == image

    assert win.load_background_sequence(image, float(Fraction(1, 30))) is True
    assert win._background_source.source_fps == float(Fraction(1, 30))

    assert win.load_background_sequence(image, -3) is True
    assert win._background_source.source_fps == 60  # 非法值回退默认


def test_browse_background_sequence_uses_fluent_fps_input(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    image = tmp_path / "frame_0000.png"
    frame = QImage(64, 36, QImage.Format.Format_RGB32)
    frame.fill(QColor("#123456"))
    assert frame.save(str(image))
    monkeypatch.setattr(
        mw.QFileDialog,
        "getOpenFileName",
        lambda *_args, **_kwargs: (str(image), ""),
    )
    captured: dict[str, object] = {}

    def get_fps(parent, title, label, **kwargs):
        captured.update(parent=parent, title=title, label=label, kwargs=kwargs)
        return 0.5, True

    monkeypatch.setattr(mw, "fluent_get_fps", get_fps)
    expected_default_fps = win._screen_settings.fps
    win._browse_background_sequence()

    assert captured == {
        "parent": win,
        "title": "图片序列帧率",
        "label": "源帧率（每秒图片数），可输小数或分数：0.5 = 每张 2 秒，1/30 = 每张 30 秒",
        "kwargs": {"value": expected_default_fps},
    }
    assert win._background_source.kind == "image_sequence"
    assert win._background_source.source_fps == 0.5


def test_browse_background_sequence_defaults_to_previous_source_fps(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    image = tmp_path / "frame_0000.png"
    frame = QImage(64, 36, QImage.Format.Format_RGB32)
    frame.fill(QColor("#123456"))
    assert frame.save(str(image))
    assert win.load_background_sequence(image, 23.976) is True
    monkeypatch.setattr(
        mw.QFileDialog,
        "getOpenFileName",
        lambda *_args, **_kwargs: (str(image), ""),
    )
    captured: dict[str, object] = {}

    def get_fps(parent, title, label, **kwargs):
        captured.update(kwargs=kwargs)
        return 23.976, True

    monkeypatch.setattr(mw, "fluent_get_fps", get_fps)
    win._browse_background_sequence()

    assert captured["kwargs"] == {"value": 23.976}


def test_build_render_job_uses_independent_audio_with_static_background(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    lrc = tmp_path / "lyrics.lrc"
    lrc.write_text("[00:00:00]a[00:01:00]\n", encoding="utf-8")
    win.load_from_lrc(lrc)
    win.set_solid_background("#000000")

    audio = tmp_path / "song.wav"
    audio.write_bytes(b"fake")
    audio_info = MediaInfo(
        path=audio, duration=5.0, video_streams=0, audio_streams=1,
        subtitle_streams=0, sample_rate=48000, channels=2,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: audio_info)
    win.load_audio(audio)
    win._export_dir_edit.setText(str(tmp_path))
    win._export_name_edit.setText("out")

    job = win._build_render_job()

    assert job.background_video_path is None
    assert job.background_source.kind == "solid"
    assert job.audio_path == audio
    assert job.include_audio is True
    assert job.duration_ms == 5000


def test_video_background_accepts_independent_audio(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "bg.mp4"
    video.write_bytes(b"video")
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"audio")
    video_info = MediaInfo(
        path=video, duration=5.0, video_streams=1, audio_streams=1,
        subtitle_streams=0, sample_rate=48000, channels=2,
        video_width=320, video_height=180, video_fps=60.0,
    )
    audio_info = MediaInfo(
        path=audio, duration=7.0, video_streams=0, audio_streams=1,
        subtitle_streams=0, sample_rate=48000, channels=2,
    )
    monkeypatch.setattr(
        mw, "probe_media", lambda probe, path: video_info if path == video else audio_info
    )

    win.load_video(video)
    assert win.load_audio(audio) is audio_info
    assert win._video_path == video
    assert win.video_info is video_info
    assert win._audio_path == audio
    assert win.audio_info is audio_info
    assert all(action.isEnabled() for action in win._audio_menu_actions)

    lrc = tmp_path / "lyrics.lrc"
    lrc.write_text("[00:00:00]a[00:01:00]\n", encoding="utf-8")
    win.load_from_lrc(lrc)
    win._export_dir_edit.setText(str(tmp_path))
    win._export_name_edit.setText("out")
    job = win._build_render_job()
    assert job.background_video_path == video
    assert job.background_source.kind == "video"
    assert job.audio_path == audio
    assert job.main_background_has_audio is True
    assert job.duration_ms == 7000


def test_switching_to_video_keeps_existing_independent_audio(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"audio")
    video = tmp_path / "silent.mp4"
    video.write_bytes(b"video")
    audio_info = MediaInfo(
        path=audio, duration=5.0, video_streams=0, audio_streams=1,
        subtitle_streams=0, sample_rate=48000, channels=2,
    )
    video_info = MediaInfo(
        path=video, duration=5.0, video_streams=1, audio_streams=0,
        subtitle_streams=0, video_width=320, video_height=180, video_fps=60.0,
    )
    monkeypatch.setattr(
        mw, "probe_media", lambda probe, path: audio_info if path == audio else video_info
    )

    win.set_solid_background("#000000")
    assert win.load_audio(audio) is audio_info
    win.load_video(video)

    assert win._video_path == video
    assert win.video_info is video_info
    assert win._audio_path == audio
    assert win.audio_info is audio_info


def test_clearing_independent_audio_restores_embedded_video_audio(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "bg.mp4"
    video.write_bytes(b"video")
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"audio")
    video_info = MediaInfo(
        path=video, duration=5.0, video_streams=1, audio_streams=1,
        subtitle_streams=0, sample_rate=48000, channels=2,
        video_width=320, video_height=180, video_fps=60.0,
    )
    audio_info = MediaInfo(
        path=audio, duration=7.0, video_streams=0, audio_streams=1,
        subtitle_streams=0, sample_rate=48000, channels=2,
    )
    win.load_video(video, info=video_info)
    assert win._audio_path == video
    assert win.load_audio(audio, info=audio_info) is audio_info

    win._clear_audio()

    assert win._video_path == video
    assert win._audio_path == video
    assert win.audio_info is video_info


def test_clearing_independent_audio_on_silent_video_leaves_it_muted(
    qapp, monkeypatch, tmp_path
):
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "silent.mp4"
    video.write_bytes(b"video")
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"audio")
    video_info = MediaInfo(
        path=video, duration=5.0, video_streams=1, audio_streams=0,
        subtitle_streams=0, video_width=320, video_height=180, video_fps=60.0,
    )
    audio_info = MediaInfo(
        path=audio, duration=5.0, video_streams=0, audio_streams=1,
        subtitle_streams=0, sample_rate=48000, channels=2,
    )
    win.load_video(video, info=video_info)
    win.load_audio(audio, info=audio_info)
    assert win._audio_path == audio

    win._clear_audio()

    assert win._video_path == video
    assert win._audio_path is None
    assert win._audio_info is None


def test_subtitle_and_video_panels_can_coexist(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)

    # 字幕
    lrc = tmp_path / "lyrics.lrc"
    lrc.write_bytes(
        b"\xef\xbb\xbf"
        + "[00:01:00]a[00:01:50]b[00:02:00]\r\n\r\n@Title=Test\r\n".encode("utf-8")
    )
    win.load_from_lrc(lrc)

    # 视频（带音频流）
    video_info = MediaInfo(
        path=tmp_path / "bg.mp4",
        duration=60,
        video_streams=1,
        audio_streams=1,
        subtitle_streams=0,
        sample_rate=48000,
        channels=2,
        video_width=1920,
        video_height=1080,
        video_fps=60.0,
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: video_info)
    win.load_video(tmp_path / "bg.mp4")

    assert win._lyrics_panel.is_populated()
    assert win._preview_panel.is_populated()
    # 音频自动来自视频
    assert win.audio_info is video_info


def test_export_tab_builds_render_job_from_loaded_media(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)

    lrc = tmp_path / "lyrics.lrc"
    lrc.write_bytes(
        b"\xef\xbb\xbf"
        + "[00:01:00]a[00:01:50]b[00:02:00]\r\n\r\n@Title=Test\r\n".encode("utf-8")
    )
    win.load_from_lrc(lrc)

    video_info = MediaInfo(
        path=tmp_path / "bg.mp4",
        duration=5.0,
        video_streams=1,
        audio_streams=1,
        subtitle_streams=0,
        video_width=1920,
        video_height=1080,
        video_fps=60.0,
        video_color_space="unknown",
        video_color_range="tv",
    )
    monkeypatch.setattr(mw, "probe_media", lambda probe, path: video_info)
    video = tmp_path / "bg.mp4"
    win.load_video(video)

    output = tmp_path / "custom.mp4"
    win._export_dir_edit.setText(str(tmp_path))
    win._export_name_edit.setText("custom")
    win._export_width_spin.setValue(1280)
    win._export_height_spin.setValue(720)
    win._export_fps_combo.setCurrentIndex(win._export_fps_combo.findData(120))
    win._export_encoder_combo.setCurrentIndex(win._export_encoder_combo.findData("nvenc"))
    win._export_preset_combo.setCurrentText("slow")
    win._export_crf_spin.setValue(23)
    job = win._build_render_job()

    assert job.background_video_path == video
    assert job.output_path == output
    assert job.width == 1280
    assert job.height == 720
    assert job.fps == 120
    assert job.duration_ms == 5000
    assert job.include_audio is True
    assert job.encoder_mode == "nvenc"
    assert job.preset == "slow"
    assert job.crf == 23
    # 2026-12-05 起三平台默认 Skia GPU 字幕导出。
    assert job.gpu_export_enabled is True
    # Untagged HD video is treated as BT.709, so the export does not convert it per frame.
    assert job.main_background_color_params == "colorspace=bt709"
    # Untagged primaries are not a wide gamut: no colour conversion is added.
    assert job.main_background_gamut_filter == ""


def test_export_output_prefills_dir_and_yurika_name(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    win._set_export_directory_settings(
        mw.EXPORT_DIR_SOURCE_VIDEO,
        "",
        persist=False,
    )

    def _info(path):
        return MediaInfo(
            path=path, duration=5.0, video_streams=1, audio_streams=0,
            subtitle_streams=0, video_width=320, video_height=180, video_fps=60.0,
        )

    monkeypatch.setattr(mw, "probe_media", lambda probe, path: _info(path))

    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    win.load_video(first_dir / "Dark spiral journey.mp4")
    assert win._export_dir_edit.text() == str(first_dir)
    assert win._export_name_edit.text() == "Dark spiral journey_yurika出力"

    # 从预览区的真实信号入口换视频，也会同时更新来源目录与输出文件名。
    win._preview_panel.pathDropped.emit(second_dir / "second.mp4")
    assert win._export_dir_edit.text() == str(second_dir)
    assert win._export_name_edit.text() == "second_yurika出力"

    # 即使旧项目手工改过文件名，主动换视频也要按新视频重新命名。
    win._export_name_edit.setText("my custom")
    win.load_video(tmp_path / "third.mp4")
    assert win._export_name_edit.text() == "third_yurika出力"

    # 固定导出文件夹是应用偏好；换视频只更新文件名，不覆盖该目录。
    fixed_dir = tmp_path / "fixed-exports"
    win._set_export_directory_settings(
        mw.EXPORT_DIR_CUSTOM,
        str(fixed_dir),
        persist=False,
    )
    win.load_video(tmp_path / "fourth.mp4")
    assert win._export_dir_edit.text() == str(fixed_dir)
    assert win._export_name_edit.text() == "fourth_yurika出力"


def test_dropped_video_syncs_export_before_preview_window_request(
    qapp, monkeypatch, tmp_path
):
    """预览窗口链路不能成为导出页同步的前置条件。"""
    win = _make_window(qapp, monkeypatch)
    win._set_export_directory_settings(
        mw.EXPORT_DIR_SOURCE_VIDEO,
        "",
        persist=False,
    )
    video = tmp_path / "new" / "replacement.mp4"
    video.parent.mkdir()
    video.write_bytes(b"fake")
    monkeypatch.setattr(
        mw,
        "probe_media",
        lambda probe, path: MediaInfo(
            path=path,
            duration=5.0,
            video_streams=1,
            audio_streams=0,
            subtitle_streams=0,
            video_width=320,
            video_height=180,
            video_fps=60.0,
        ),
    )

    export_state_at_preview_request = []
    monkeypatch.setattr(
        win,
        "_request_preview_window",
        lambda: export_state_at_preview_request.append(
            (win._export_dir_edit.text(), win._export_name_edit.text())
        ),
    )

    win._preview_panel.pathDropped.emit(video)

    assert export_state_at_preview_request == [
        (str(video.parent), "replacement_yurika出力")
    ]


def test_loading_project_video_keeps_saved_output_name(qapp, monkeypatch, tmp_path):
    win = _make_window(qapp, monkeypatch)
    video = tmp_path / "source.mp4"
    video.write_bytes(b"fake")
    win._export_name_edit.setText("工程保存的输出名")
    win._export_auto_name = "工程保存的输出名"

    monkeypatch.setattr(
        mw,
        "probe_media",
        lambda probe, path: MediaInfo(
            path=path,
            duration=5.0,
            video_streams=1,
            audio_streams=0,
            subtitle_streams=0,
            video_width=1920,
            video_height=1080,
            video_fps=60.0,
        ),
    )

    win._apply_project_data(
        {
            "background": {
                "kind": "video",
                "path": str(video),
                "color": "#000000",
            },
            "output": {
                "output_path": str(tmp_path / "工程保存的输出名.mp4"),
            },
        }
    )

    assert win._export_name_edit.text() == "工程保存的输出名"


def _install_active_render(win):
    class FakeThread:
        def isRunning(self):
            return True

    class FakeWorker:
        def __init__(self):
            self.cancel_called = False

        def cancel(self):
            self.cancel_called = True

    worker = FakeWorker()
    win._render_thread = FakeThread()
    win._render_worker = worker
    win._export_stop_button.setEnabled(True)
    return worker


def test_stop_render_export_confirms_before_requesting_cancel(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    worker = _install_active_render(win)
    questions = []

    def confirm(*args, **kwargs):
        questions.append((args, kwargs))
        return True

    monkeypatch.setattr(mw, "fluent_question", confirm)

    win._stop_render_export()

    assert len(questions) == 1
    args, kwargs = questions[0]
    assert args[0] is win
    assert args[1] == "停止导出"
    assert "未完成文件" in args[2]
    assert kwargs == {
        "yes_text": "停止导出",
        "no_text": "继续导出",
        "default_cancel": True,
    }
    assert worker.cancel_called is True
    assert win._export_stop_button.isEnabled() is False
    assert "停止导出" in win._export_status_label.text()


def test_stop_render_export_keeps_running_when_confirmation_is_rejected(
    qapp, monkeypatch
):
    win = _make_window(qapp, monkeypatch)
    worker = _install_active_render(win)
    win._export_status_label.setText("正在导出… 10/100 帧")
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: False)

    win._stop_render_export()

    assert worker.cancel_called is False
    assert win._export_stop_button.isEnabled() is True
    assert win._export_status_label.text() == "正在导出… 10/100 帧"


def test_stop_render_export_skips_cancel_when_runtime_finished_during_dialog(
    qapp, monkeypatch
):
    """确认框是非模态嵌套循环，期间导出可能已收尾：不得再下「正在停止导出…」闩锁。"""
    win = _make_window(qapp, monkeypatch)
    worker = _install_active_render(win)
    calls = {"count": 0}

    class FlippableThread:
        def isRunning(self):
            calls["count"] += 1
            return calls["count"] == 1  # 弹框前活跃，确认后线程已结束

    win._render_thread = FlippableThread()
    win._export_status_label.setText("正在导出… 10/100 帧")

    def confirm_then_finish(*_args, **_kwargs):
        # 模拟确认框打开期间导出完成：finish 回调重写按钮与文案，
        # 线程随后退出（下一次 isRunning 返回 False）。
        win._export_stop_button.setEnabled(False)
        win._export_status_label.setText("导出完成: out.mp4")
        return True

    monkeypatch.setattr(mw, "fluent_question", confirm_then_finish)

    win._stop_render_export()

    assert worker.cancel_called is False
    # 不得把 finish 回调写好的终态改写成永远等不到更新的「正在停止导出…」。
    assert win._export_status_label.text() == "导出完成: out.mp4"
    assert win._export_stop_button.isEnabled() is False


def test_render_log_does_not_flash_ffmpeg_command_in_status(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    # 页面隐藏期间 log 会转为 pending 攒批（见 background_throttle），
    # 这两个用例验证的是可见路径的文本行为。
    win.show()
    qapp.processEvents()
    win._export_status_label.setText("正在准备导出…")

    win._on_render_log("执行命令:")
    assert win._export_status_label.text() == "正在准备导出…"

    win._on_render_log("ffmpeg -y -c:v h264_nvenc output.mp4")
    assert win._export_status_label.text() == "正在准备导出…"

    win._on_render_log("多进程导出: 8 个 worker")
    assert win._export_status_label.text() == "多进程导出: 8 个 worker"


def test_render_log_does_not_flash_late_sei_warning_in_status(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    win.show()
    qapp.processEvents()
    progress = "正在导出… 3002/10079 帧"
    win._export_status_label.setText(progress)

    win._on_render_log(
        "[h264 @ 000001b8440d22c0] Late SEI is not implemented. "
        "Update your FFmpeg version to the newest one from Git."
    )
    assert win._export_status_label.text() == progress

    win._on_render_log(
        "[h264 @ 000001b8440d22c0] If you want to help, upload a sample of this file "
        "to https://streams.videolan.org/upload/ and contact the ffmpeg-devel mailing list."
    )
    assert win._export_status_label.text() == progress


# ---------------------------------------------------------------------------
# 布局完整性
# ---------------------------------------------------------------------------


def test_window_shell_components_present(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)

    # 顶部命令栏中的工作区导航 + stack
    assert win._nav_btns is not None
    assert len(win._nav_btns) == 2
    assert win._stack.count() == 2

    # 四区 widget 已挂载
    assert win._lyrics_panel is not None
    assert win._preview_panel is not None
    assert win._transport_bar is not None
    assert win._property_panel is not None
    assert win._tracks_view is not None
    assert isinstance(win._preview_tab, mw.PreviewWorkspaceView)
    preview_controls = win._preview_tab.controls
    assert preview_controls.preview_panel is win._preview_panel
    assert preview_controls.lyrics_panel is win._lyrics_panel
    assert preview_controls.property_panel is win._property_panel
    assert preview_controls.tracks_view is win._tracks_view
    assert win._export_start_button is not None
    assert win._export_stop_button is not None
    assert win._export_stop_button.isEnabled() is False
    assert win._export_encoder_combo is not None
    assert win._export_preset_combo is not None
    assert win._export_crf_spin.value() == 16.5
    assert win._export_crf_spin.text() == "16.5"
    assert win._export_preset_combo.currentData() == "faster_tuned"
    assert isinstance(win._bottom_navigation, WorkspaceSwitcher)
    assert isinstance(win._export_dir_edit, LineEdit)
    assert isinstance(win._export_name_edit, LineEdit)
    assert isinstance(win._export_codec_combo, ComboBox)
    assert win._export_codec_combo.currentData() == "h264"
    assert isinstance(win._export_encoder_combo, ComboBox)
    assert isinstance(win._export_crf_spin, DoubleSpinBox)
    assert isinstance(win._export_progress, ProgressBar)
    assert isinstance(win._export_start_button, PrimaryPushButton)
    assert isinstance(win._export_stop_button, PushButton)
    assert isinstance(win._lyrics_panel._add_source_btn, TransparentToolButton)
    assert isinstance(win._lyrics_panel._remove_source_btn, TransparentToolButton)

    # 属性面板 7 个分类页（顶部 segmented 导航，页面用 accessibleName 标注）
    assert win._property_panel.count() == 7
    assert [win._property_panel.widget(i).accessibleName() for i in range(7)] == [
        "角色",
        "布局",
        "时间",
        "特效",
        "标题",
        "背景/音频",
        "前黑/后黑",
    ]


def test_workspace_navigation_switches_export_and_back_to_preview(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)

    win._nav_btns["export"].click()
    qapp.processEvents()
    assert win._stack.currentWidget() is win._export_tab
    assert win._bottom_navigation.currentRouteKey() == "export"

    win._nav_btns["preview"].click()
    qapp.processEvents()
    assert win._stack.currentWidget() is win._preview_tab
    assert win._bottom_navigation.currentRouteKey() == "preview"


def test_preview_window_button_is_anchored_to_preview_tab_only(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    win.resize(1280, 720)
    win._video_settings_panel.set_populated(True)
    win.show()
    qapp.processEvents()

    button = win._show_preview_btn
    font_tab = win._property_panel._navigation.widget("font")
    assert button.parentWidget() is win._property_panel._navigation_row
    assert win._preview_tab.isAncestorOf(button)
    assert not win._export_tab.isAncestorOf(button)
    assert button.isVisible() is True
    assert button.height() == font_tab.height()
    font_tab_top = font_tab.mapTo(
        win._property_panel._navigation_row,
        QPoint(0, 0),
    ).y()
    assert button.geometry().top() == font_tab_top
    right_margin = (
        win._property_panel._navigation_layout.contentsMargins().right()
    )
    assert (
        button.geometry().right()
        == win._property_panel._navigation_row.width() - right_margin - 1
    )

    win._nav_btns["export"].click()
    qapp.processEvents()
    assert button.isVisible() is False

    win._nav_btns["preview"].click()
    qapp.processEvents()
    assert button.isVisible() is True
    win.close()


class _FakeSkiaDiagnostics:
    """Skia 诊断测量桩：余白与时间诊断各由一个可替换的函数给出。"""

    def __init__(self, margins=None, timing=None):
        self.margins = margins or (lambda *_args: [])
        self.timing = timing or (lambda *_args: [])

    def margin_warnings(self, track, style, width, height):
        return self.margins(track, style, width, height)

    def timing_diagnostics(self, width, height, track, style):
        return self.timing(width, height, track, style)


def _use_fake_skia_diagnostics(monkeypatch, win, **kwargs):
    """让窗口的余白检查改用测量桩，并跳过 GUI 线程的字体准备。"""
    fake = _FakeSkiaDiagnostics(**kwargs)
    original = win._skia_editor_measurements
    monkeypatch.setattr(
        win,
        "_skia_editor_measurements",
        lambda consumer: fake if consumer == "diagnostics" else original(consumer),
    )
    monkeypatch.setattr(win, "_skia_editor_fonts_pending", lambda *_args: False)
    return fake


def _drain_margin_check(win, qapp, timeout_s: float = 5.0) -> None:
    """等待余白检查后台线程完成并把结果送回 GUI 线程。

    ``_check_layout_margins`` 已改为后台线程计算 + 队列信号回传；直接同步
    断言的旧写法拿不到刚算完的结果。
    """
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline and (
        win._margin_check_busy
        or win._margin_check_waiting_for_tracks
        or win._tracks_window_worker_busy
    ):
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()


def test_layout_issue_button_lists_and_jumps_to_problem_line(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar(text="短句", start_ms=1_000)], end_ms=2_000),
            TimingLine(
                chars=[TimingChar(text="这是一句超长歌词", start_ms=4_200)],
                end_ms=5_000,
            ),
        ]
    )
    warning = mw.LayoutMarginWarning(
        line_index=1,
        text="这是一句超长歌词",
        level="overflow",
        left=-20,
        right=1940,
    )
    diagnostics = _use_fake_skia_diagnostics(
        monkeypatch, win, margins=lambda *_args: [warning]
    )
    toast_calls: list[dict] = []
    monkeypatch.setattr(
        mw.InfoBar,
        "warning",
        lambda **kwargs: toast_calls.append(kwargs),
    )
    preview_calls: list[bool] = []
    monkeypatch.setattr(
        win,
        "_show_preview_window",
        lambda: preview_calls.append(True),
    )

    win._apply_timing_track(track, None)
    win._check_layout_margins()
    _drain_margin_check(win, qapp)
    win.resize(1280, 720)
    win._video_settings_panel.set_populated(True)
    win.show()
    qapp.processEvents()

    assert toast_calls
    # 余白提示不能只报行号：手工构造的警告缺定位时按当前轨道补齐 S/P/T。
    assert "S1 P1 T2（第 2 行）" in toast_calls[0]["content"]
    assert win._layout_issues_button.isVisible() is True
    assert (
        win._layout_issues_button.geometry().right()
        < win._show_preview_btn.geometry().left()
    )
    assert win._layout_issues_button.toolTip() == "当前字幕诊断（1 条）"

    win._show_layout_issues()
    qapp.processEvents()
    dialog = win._layout_issues_dialog
    assert dialog is not None
    assert dialog._list_widget.count() == 1
    item = dialog._list_widget.item(0)
    assert "主字幕 · S1 P1 T2（第 2 行）" in item.text()
    assert "字幕溢出画面" in item.text()
    assert "测得范围" in dialog._detail.toPlainText()

    dialog._list_widget.itemClicked.emit(item)
    qapp.processEvents()
    assert (
        win._lyrics_panel.table_widget.currentRow()
        == win._lyrics_panel._display_row_for_track_line(1)
    )
    assert win._transport_bar.current_time_ms == 4_200
    assert preview_calls == [True]

    timing = mw.LayoutTimingDiagnostic(
        kind="timing",
        line_indices=(1,),
        title="时间窗口自动压缩",
        summary="第 2 行退场被提前",
        detail="基础自动窗口：00:03.000 – 00:06.000\n最终消费窗口：00:03.000 – 00:05.100",
    )
    diagnostics.margins = lambda *_args: []
    diagnostics.timing = lambda *_args: [timing]
    # 换桩后清逐轨结果缓存：缓存按输入签名复用，monkeypatch 打破了
    # 「结果纯函数于输入」的假设，需显式作废。
    win._layout_issue_cache.clear()
    win._check_layout_margins()
    _drain_margin_check(win, qapp)
    assert win._layout_issues_button.toolTip() == "当前字幕诊断（1 条）"
    assert dialog._list_widget.count() == 1
    assert "时间窗口自动压缩" in dialog._list_widget.item(0).text()
    assert "最终消费窗口" in dialog._detail.toPlainText()

    diagnostics.timing = lambda *_args: []
    win._layout_issue_cache.clear()
    win._check_layout_margins()
    _drain_margin_check(win, qapp)
    assert win._layout_issues_button.isHidden() is True
    assert dialog._summary_label.text().startswith("未发现字幕布局或时间问题")
    win.close()


def test_collect_layout_issues_caches_by_layout_signature(qapp, monkeypatch):
    """逐轨诊断缓存：纯绘制字段变化复用结果，布局字段变化重算。

    缓存 key 与引擎布局缓存的签名口径一致（``lyric_layout_style_signature``
    剔除纯绘制字段），调配色不再重跑整条测量链路；字号属于布局输入，
    变化必须作废缓存。
    """
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(text="あ", start_ms=1_000)], end_ms=2_000
            )
        ]
    )
    win._apply_timing_track(track, None)
    calls: list[tuple] = []

    def counting_check(source_track, source_style, width, height):
        calls.append(("margin", source_style.stroke_color, source_style.font_size_px))
        return [
            mw.LayoutMarginWarning(
                line_index=0, text="あ", level="overflow", left=-5, right=1925
            )
        ]

    skia = _FakeSkiaDiagnostics(margins=counting_check)

    style_paint = Style()
    style_paint.stroke_color = "#112233"
    first = win._collect_layout_issues(
        tracks=[track], style=style_paint, logical_w=1920, logical_h=1080, skia=skia
    )
    assert calls, "首次收集必须真正执行测量"

    # 纯绘制字段（描边颜色）变化：签名不变 → 直接复用，不再调测量。
    style_repaint = Style()
    style_repaint.stroke_color = "#445566"
    second = win._collect_layout_issues(
        tracks=[track], style=style_repaint, logical_w=1920, logical_h=1080, skia=skia
    )
    assert len(calls) == 1, "纯绘制字段变化不应触发诊断重算"
    assert second == first

    # 布局字段（字号）变化：签名变化 → 重算并更新缓存。
    style_layout = Style()
    style_layout.stroke_color = "#445566"
    style_layout.font_size_px = style_layout.font_size_px + 10
    win._collect_layout_issues(
        tracks=[track], style=style_layout, logical_w=1920, logical_h=1080, skia=skia
    )
    assert len(calls) == 2, "布局字段变化必须作废缓存重算"

    # 标题条目与音量柱/指示灯的纯外观编辑（属性面板标题页 / 特效页）：
    # 不参与歌词行布局，签名必须保持稳定——调它们不得连带重测歌词诊断。
    style_title = Style()
    style_title.font_size_px = style_layout.font_size_px
    style_title.title_overlays = [
        TitleOverlay(enabled=True, text_template="副标题 {artist}")
    ]
    win._collect_layout_issues(
        tracks=[track], style=style_title, logical_w=1920, logical_h=1080, skia=skia
    )
    style_fx = Style()
    style_fx.font_size_px = style_layout.font_size_px
    style_fx.volume_fill_color = "#101010"
    style_fx.volume_column_width = 9
    style_fx.lit_style = "heart"
    style_fx.lit_appearance_mode = "custom"
    style_fx.lit_auto_size_ratio_pct = 80
    win._collect_layout_issues(
        tracks=[track], style=style_fx, logical_w=1920, logical_h=1080, skia=skia
    )
    assert len(calls) == 2, "标题/音量柱外观/指示灯外观编辑不应触发诊断重算"

    # 音量柱开关属于时序输入（段首信号窗口），必须作废缓存。
    style_signal = Style()
    style_signal.font_size_px = style_layout.font_size_px
    style_signal.volume_enabled = not Style().volume_enabled
    win._collect_layout_issues(
        tracks=[track], style=style_signal, logical_w=1920, logical_h=1080, skia=skia
    )
    assert len(calls) == 3, "音量柱开关改变信号窗口，必须重算"

    # 轨道内容变化同样作废缓存。
    track.lines[0].end_ms = 3_000
    win._collect_layout_issues(
        tracks=[track], style=style_signal, logical_w=1920, logical_h=1080, skia=skia
    )
    assert len(calls) == 4, "轨道内容变化必须作废缓存重算"
    win.close()


def test_collect_layout_issues_measures_with_skia_only(qapp, monkeypatch):
    """诊断只按 Skia 几何测量；无测量或 Skia 测量失败时不报条目，两种结果不共用缓存。"""
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar(text="あ", start_ms=1_000)], end_ms=2_000)]
    )
    win._apply_timing_track(track, None)
    skia_warning = mw.LayoutMarginWarning(
        line_index=0, text="あ", level="overflow", left=-5, right=1925
    )

    class Skia:
        def margin_warnings(self, source_track, source_style, width, height):
            assert (width, height) == (1920, 1080)
            return [skia_warning]

        def timing_diagnostics(self, *_args):
            return []

    class FailingSkia:
        def margin_warnings(self, *_args):
            raise ValueError("Skia 测量失败")

        def timing_diagnostics(self, *_args):
            raise AssertionError("margin failure already ended the measurement")

    style = Style()
    unmeasured = win._collect_layout_issues(
        tracks=[track], style=style, logical_w=1920, logical_h=1080
    )
    assert unmeasured == []

    measured = win._collect_layout_issues(
        tracks=[track], style=style, logical_w=1920, logical_h=1080, skia=Skia()
    )
    assert [issue.warning for issue in measured] == [skia_warning]

    win._layout_issue_cache.clear()
    failed = win._collect_layout_issues(
        tracks=[track],
        style=style,
        logical_w=1920,
        logical_h=1080,
        skia=FailingSkia(),
    )
    assert failed == []
    win.close()


def test_skia_editor_measurements_share_one_metrics_session(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    windows = win._skia_editor_measurements("windows")
    diagnostics = win._skia_editor_measurements("diagnostics")
    assert windows is not None and diagnostics is not None
    # Separate geometry caches, one metrics session; nothing launched yet.
    assert windows is not diagnostics
    assert windows._metrics is diagnostics._metrics is win._skia_editor_metrics
    assert win._skia_editor_metrics._session is None
    assert win._skia_editor_measurements("windows") is windows
    win.close()


def test_skia_editor_fonts_prepare_on_gui_thread_before_resuming(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar(text="あ", start_ms=1_000)], end_ms=2_000)]
    )

    class Metrics:
        ready = False
        steps = 0

        def fonts_ready(self, tracks, style):
            return self.ready

        def font_preparation_steps(self, tracks, style):
            for _ in range(3):
                self.steps += 1
                yield
            self.ready = True

        def shutdown(self):
            pass

    metrics = Metrics()
    win._skia_editor_metrics = metrics
    resumed: list[int] = []

    def resume() -> None:
        resumed.append(metrics.steps)

    assert win._skia_editor_fonts_pending([track], Style(), resume)
    assert win._skia_editor_fonts_pending([track], Style(), resume)
    assert resumed == [] and metrics.steps == 0
    deadline = time.monotonic() + 5
    while not resumed and time.monotonic() < deadline:
        qapp.processEvents()
    assert resumed == [3]
    assert not win._skia_editor_fonts_pending([track], Style(), resume)
    win.close()


def test_show_layout_issues_uses_background_results(qapp, monkeypatch):
    """诊断对话框路径不再在 GUI 线程同步重算，直接展示后台维护的结果。"""
    win = _make_window(qapp, monkeypatch)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(text="い", start_ms=1_000)], end_ms=2_000
            )
        ]
    )
    win._apply_timing_track(track, None)
    collect_threads: list[str] = []

    def fake_collect(**kwargs):
        collect_threads.append(threading.current_thread().name)
        return []

    monkeypatch.setattr(win, "_collect_layout_issues", fake_collect)

    # 未跑过后台检查时打开对话框：不在 GUI 线程同步重算，展示后由后台回填。
    # （错峰下诊断可能先排队等轨道窗口重算完成，等待真实结果而非 busy 标志。）
    assert win._layout_issues_ready is False
    win._show_layout_issues()
    deadline = time.perf_counter() + 5.0
    while time.perf_counter() < deadline and not collect_threads:
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()
    assert collect_threads, "应触发一次后台诊断"
    assert "MainThread" not in collect_threads, (
        "对话框路径不得在 GUI 线程同步收集诊断"
    )

    # 后台结果送达后再次打开：直接复用，不新增任何收集。
    assert win._layout_issues_ready is True
    before = len(collect_threads)
    win._show_layout_issues()
    assert len(collect_threads) in (before, before + 1)
    if len(collect_threads) == before + 1:
        assert collect_threads[-1] != "MainThread"
    win.close()


def test_timeline_line_selection_switches_source_and_selects_row(
    qapp, monkeypatch, tmp_path
):
    """点击底部字幕轨道的句子块 → 歌词列表切到对应源并选中该行。"""
    win = _make_window(qapp, monkeypatch)
    win._apply_timing_track(
        TimingTrack(
            lines=[
                TimingLine(chars=[TimingChar(text="あ", start_ms=1_000)], end_ms=2_000),
                TimingLine(is_blank=True),
                TimingLine(chars=[TimingChar(text="け", start_ms=3_500)], end_ms=4_500),
            ]
        ),
        None,
    )
    extra_track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar(text="こ", start_ms=1_200)], end_ms=2_000),
            TimingLine(chars=[TimingChar(text="そ", start_ms=3_000)], end_ms=4_000),
        ]
    )
    win._extra_sources = [
        mw.ExtraSubtitleSource(
            name="コーラス", path=tmp_path / "extra.lrc", track=extra_track
        )
    ]
    win._refresh_source_ui()
    win._sync_tracks_view()

    # 同源（主字幕）选中：不切源，直接选中并滚动到该行（中间隔空行 → 行 2）
    win._tracks_view.lineSelected.emit(0, 2)
    assert win._lyrics_panel.current_source_index() == 0
    assert win._lyrics_panel.table_widget.currentRow() == (
        win._lyrics_panel._display_row_for_track_line(2)
    )

    # 副字幕源（轨道 1）：切源后选中该轨的行
    win._tracks_view.lineSelected.emit(1, 1)
    assert win._lyrics_panel.current_source_index() == 1
    extra_row = win._lyrics_panel._display_row_for_track_line(1)
    assert extra_row is not None
    assert win._lyrics_panel.table_widget.currentRow() == extra_row

    # 越界行号静默忽略，不抛异常也不改选区
    win._tracks_view.lineSelected.emit(0, 99)
    assert win._lyrics_panel.current_source_index() == 1
    win.close()


def test_lyrics_row_click_selects_and_reveals_timeline_block(qapp, monkeypatch):
    """点击歌词列表某行 → 底部字幕轨道选中该句块并把视口跳过去。"""
    win = _make_window(qapp, monkeypatch)
    win._apply_timing_track(
        TimingTrack(
            lines=[
                TimingLine(chars=[TimingChar(text="あ", start_ms=1_000)], end_ms=2_000),
                TimingLine(chars=[TimingChar(text="遠", start_ms=40_000)], end_ms=42_000),
            ]
        ),
        None,
    )
    assert win._tracks_view.view_start_ms == 0

    win._lyrics_panel.rowClicked.emit(1)

    assert win._tracks_view._selected == (0, 1)
    start = win._tracks_view.view_start_ms
    end = start + win._tracks_view.view_span_ms
    assert start > 0
    assert start <= 40_000 and 42_000 <= end  # 远块被完整带回视口
    assert win._transport_bar.current_time_ms == 40_000
    win.close()


def test_selected_lyrics_bring_the_layout_page_along(qapp, monkeypatch, tmp_path):
    """选中一行歌词 → 布局页切换到它用的布局并翻到那一页，不改动工程。"""

    def track(*starts):
        return TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar(text="あ", start_ms=start)], end_ms=start + 900
                )
                for start in starts
            ]
        )

    win = _make_window(qapp, monkeypatch)
    main = track(1_000, 2_000, 20_000, 21_000, 40_000, 41_000)
    win._apply_timing_track(main, None)
    extra = track(1_200, 2_200, 30_000, 31_000)
    win._extra_sources = [
        mw.ExtraSubtitleSource(name="コーラス", path=tmp_path / "e.lrc", track=extra)
    ]
    win._refresh_source_ui()
    win._sync_tracks_view()
    panel = win._property_panel
    win._video_settings_panel.set_populated(True)
    panel.setCurrentIndex(1)
    win.show()
    stage = panel._layout_stage

    def shown():
        QTest.qWait(20)
        page = stage.pages[stage.page] if stage.pages else ()
        return panel.current_layout_index(), [stage.source.track.lines[i] for i in page]

    def line_layout(line):
        return int(line.layout_index or 0)

    win._lyrics_panel.rowClicked.emit(3)
    assert shown() == (line_layout(main.lines[3]), main.lines[2:4])

    # 在列表里给选中的行换布局，布局页跟着换
    layouts = win._style.layouts
    current = line_layout(main.lines[3])
    other = next(
        i
        for i, layout in enumerate(layouts, 1)
        if len(layout.line_alignments) >= 2 and i != current
    )
    win._lyrics_panel.layoutChangeRequested.emit([3], other)
    assert line_layout(main.lines[3]) == other
    index, lines = shown()
    assert index == other
    assert main.lines[3] in lines

    # 撤销、重做这次换布局，布局页也跟着换回去；手动选过别的布局后就不再跟
    def primary():
        return win._active_track().lines

    win._undo_edit()
    index, lines = shown()
    assert index == line_layout(primary()[3]) == current
    assert primary()[3] in lines
    win._redo_edit()
    assert shown()[0] == line_layout(primary()[3]) == other
    combo = panel._layout_combo
    manual = next(i for i in range(len(layouts) + 1) if i not in (current, other))
    combo.setCurrentIndex(combo.findData(manual))
    win._undo_edit()
    assert line_layout(primary()[3]) == current
    assert shown() == (manual, [])  # 没有歌词用它，只显示布局示意
    win._redo_edit()
    main = win._active_track()

    # 点别的行回到它自己的布局；点轨道上的句子块会先切换字幕源
    before = len(win._undo_stack)
    win._lyrics_panel.rowClicked.emit(4)
    index, lines = shown()
    assert index == line_layout(main.lines[4]) != other
    assert main.lines[4] in lines
    win._tracks_view.lineSelected.emit(1, 2)
    index, lines = shown()
    assert stage.source.track is extra
    assert index == line_layout(extra.lines[2])
    assert extra.lines[2] in lines
    assert len(win._undo_stack) == before
    win.close()


def test_playback_shortcut_is_disabled_outside_preview_tab(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    toggles: list[bool] = []
    monkeypatch.setattr(
        win._transport_bar, "toggle_play", lambda: toggles.append(True)
    )
    assert win._space_shortcut.isEnabled() is True

    win._nav_btns["export"].click()
    qapp.processEvents()

    assert win._space_shortcut.isEnabled() is False
    win._space_shortcut.activated.emit()
    assert toggles == []

    win._nav_btns["preview"].click()
    qapp.processEvents()
    assert win._space_shortcut.isEnabled() is True
    win._space_shortcut.activated.emit()
    assert toggles == [True]


def test_preview_window_is_visible_only_on_preview_tab_and_pauses(
    qapp, monkeypatch
):
    win = _make_window(qapp, monkeypatch)
    win.resize(1280, 720)
    win.show()
    qapp.processEvents()
    paused: list[bool] = []
    monkeypatch.setattr(win._transport_bar, "pause", lambda: paused.append(True))
    win._transport_bar.set_time(1234)

    win._show_preview_window()
    qapp.processEvents()
    preview_geometry = win._preview_window.geometry()
    assert win._preview_window.isVisible() is True

    win._nav_btns["export"].click()
    qapp.processEvents()
    assert win._preview_window.isVisible() is False
    assert paused
    assert win._transport_bar.current_time_ms == 1234

    win._nav_btns["preview"].click()
    qapp.processEvents()
    assert win._preview_window.isVisible() is True
    assert win._preview_window.geometry() == preview_geometry
    assert win._transport_bar.current_time_ms == 1234
    win.close()


def test_preview_window_hides_across_workflow_visibility_and_restores_paused(
    qapp, monkeypatch
):
    win = _make_window(qapp, monkeypatch)
    win.show()
    qapp.processEvents()
    paused: list[bool] = []
    monkeypatch.setattr(win._transport_bar, "pause", lambda: paused.append(True))
    win._show_preview_window()
    qapp.processEvents()
    assert win._preview_window.isVisible() is True

    win.hide()
    qapp.processEvents()
    assert win._preview_window.isVisible() is False
    assert paused

    win.show()
    qapp.processEvents()
    assert win._preview_window.isVisible() is True
    win.close()


def test_user_closed_preview_does_not_reopen_after_context_switch(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    win.show()
    qapp.processEvents()
    win._show_preview_window()
    qapp.processEvents()

    win._preview_window._close_button.click()
    qapp.processEvents()
    assert win._preview_window_requested is False
    assert win._preview_window.isVisible() is False

    win._nav_btns["export"].click()
    win._nav_btns["preview"].click()
    qapp.processEvents()
    assert win._preview_window.isVisible() is False
    win.close()


def test_preview_request_is_deferred_while_hidden_or_exporting(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    win._request_preview_window()
    assert win._preview_window.isVisible() is False

    win.show()
    qapp.processEvents()
    assert win._preview_window.isVisible() is True

    win._render_thread = object()
    win._sync_preview_window_visibility()
    qapp.processEvents()
    assert win._preview_window.isVisible() is False

    win._render_thread = None
    win._sync_preview_window_visibility()
    qapp.processEvents()
    assert win._preview_window.isVisible() is True
    win.close()


def test_lyrics_list_numbers_computed_pages_without_page_plan(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    lines = [
        TimingLine(chars=[TimingChar(text=text, start_ms=i * 1000)], end_ms=(i + 1) * 1000)
        for i, text in enumerate(("感傷", "哀しみ", "真っ白", "わたし"))
    ]
    lines[2].break_before = "page"
    lines[3].break_before = "paragraph"
    win._lyrics_panel.set_track(TimingTrack(lines=lines))

    panel = win._lyrics_panel
    assert [panel._table.item(row, COL_LANE).text() for row in range(4)] == ["P1", "P1", "P2", "P3"]
    assert [panel.shows_page_value(row) for row in range(4)] == [True, False, True, True]


def test_preview_window_corners_stay_above_player_controls(qapp, monkeypatch):
    """控制栏显示后，四角仍须命中无边框窗口的 resize grip。"""
    win = _make_window(qapp, monkeypatch)
    preview = win._preview_window
    preview.resize(800, 450)
    preview.show()
    qapp.processEvents()
    preview.show_controls()

    edge = mw.Qt.Edge
    expected = {
        QPoint(2, 2): (edge.TopEdge | edge.LeftEdge).value,
        QPoint(preview.width() - 3, 2): (edge.TopEdge | edge.RightEdge).value,
        QPoint(2, preview.height() - 3): (edge.BottomEdge | edge.LeftEdge).value,
        QPoint(preview.width() - 3, preview.height() - 3): (
            edge.BottomEdge | edge.RightEdge
        ).value,
    }
    for point, edge_bits in expected.items():
        hit = preview.childAt(point)
        assert isinstance(hit, mw._WindowEdgeGrip)
        assert hit._edge_bits == edge_bits


def test_preview_window_resizes_from_all_four_corners(qapp, monkeypatch):
    win = _make_window(qapp, monkeypatch)
    preview = win._preview_window
    preview.show()
    qapp.processEvents()

    edge = Qt.Edge
    cases = [
        (edge.TopEdge | edge.LeftEdge, -30, -20),
        (edge.TopEdge | edge.RightEdge, 30, -20),
        (edge.BottomEdge | edge.LeftEdge, -30, 20),
        (edge.BottomEdge | edge.RightEdge, 30, 20),
    ]
    for edges, dx, dy in cases:
        preview.setGeometry(100, 100, 800, 450)
        qapp.processEvents()
        grip = next(g for g in preview._edge_grips if g._edge_bits == edges.value)
        QTest.mousePress(grip, Qt.MouseButton.LeftButton, pos=QPoint(7, 7))
        QTest.mouseMove(grip, QPoint(7 + dx, 7 + dy))
        QTest.mouseRelease(
            grip,
            Qt.MouseButton.LeftButton,
            pos=QPoint(7 + dx, 7 + dy),
        )
        qapp.processEvents()

        assert preview.width() == 830
        assert preview.height() == 470


def test_drop_panel_accepts_correct_extensions(qapp, monkeypatch, tmp_path):
    """歌词 / 预览两个拖拽面板的扩展名校验。"""
    win = _make_window(qapp, monkeypatch)

    lrc = tmp_path / "x.lrc"
    lrc.write_text("[00:00:00]a[00:00:50]", encoding="utf-8")
    mp4 = tmp_path / "x.mp4"
    mp4.write_bytes(b"\x00")
    png = tmp_path / "x.png"
    png.write_bytes(b"\x00")

    assert win._lyrics_panel.accepts(lrc) is True
    kra = tmp_path / "x.KRA"
    kra.write_text("[00:01.00]<00:01.00>a<00:02.00>", encoding="utf-8")
    assert win._lyrics_panel.accepts(kra) is True
    assert win._lyrics_panel.accepts(mp4) is False

    assert win._preview_panel.accepts(mp4) is True
    assert win._preview_panel.accepts(png) is True
    gif = tmp_path / "loop.GIF"
    gif.write_bytes((Path(__file__).parent / "data/guide_anim_3frames.gif").read_bytes())
    assert win._preview_panel.accepts(gif) is True
    assert win._preview_panel.accepts(lrc) is False

    actions = [
        win._preview_panel._empty_actions.itemAt(i).widget().text()
        for i in range(win._preview_panel._empty_actions.count())
    ]
    assert actions == ["视频", "图片 / GIF", "图片序列", "纯色", "音频可视化"]


def test_preview_workspace_background_actions_reach_coordinator(qapp, monkeypatch):
    calls = []
    handlers = {
        "_browse_video": "video",
        "_browse_background_image": "image",
        "_browse_background_sequence": "sequence",
        "_choose_solid_background": "solid",
        "_choose_audio_visualizer": "visualizer",
    }
    for method_name, call_name in handlers.items():
        monkeypatch.setattr(
            mw.SubtitleRenderWindow,
            method_name,
            lambda self, name=call_name: calls.append(name),
        )

    win = _make_window(qapp, monkeypatch)
    try:
        for panel in (win._preview_panel, win._video_settings_panel):
            for index in range(panel._empty_actions.count()):
                panel._empty_actions.itemAt(index).widget().click()

        assert calls == [
            "video",
            "image",
            "sequence",
            "solid",
            "visualizer",
            "video",
            "image",
            "sequence",
            "solid",
            "visualizer",
        ]
    finally:
        win.close()


def test_empty_state_audio_visualizer_action_opens_and_enables_the_visualizer(qapp, monkeypatch):
    from krok_helper.subtitle_render.domain.background import BackgroundSource
    from krok_helper.subtitle_render.frontend.properties.pages.registry import property_page_index

    win = _make_window(qapp, monkeypatch)
    try:
        assert win._background_source is None
        assert win._project_document.audio_visualizer is None
        button = next(
            win._preview_panel._empty_actions.itemAt(index).widget()
            for index in range(win._preview_panel._empty_actions.count())
            if win._preview_panel._empty_actions.itemAt(index).widget().text() == "音频可视化"
        )

        button.click()

        assert win._background_source == BackgroundSource()
        assert win._preview_panel.is_populated()
        assert win._video_settings_panel.is_populated()
        panel = win._property_panel
        assert panel.currentIndex() == property_page_index("background")
        assert panel._background_views.current() == "visualizer"
        config = win._project_document.audio_visualizer
        assert config is not None and config.enabled
        assert panel._visualizer_board.config == config
    finally:
        win.close()


def test_drop_panel_empty_actions_wrap_inside_a_narrow_panel(qapp):
    from krok_helper.subtitle_render.frontend.widgets.drop_panel import DropPanel

    panel = DropPanel(extensions=set(), empty_title="拖入背景素材", empty_hint="提示")
    try:
        for text in ("视频", "图片 / GIF", "图片序列", "纯色", "音频可视化"):
            panel.add_empty_action(text, lambda: None)
        panel.resize(280, 360)
        panel.show()
        qapp.processEvents()
        rects = [
            panel._empty_actions.itemAt(index).widget().geometry()
            for index in range(panel._empty_actions.count())
        ]
        assert len({rect.top() for rect in rects}) > 1
        assert all(panel._empty_page.rect().contains(rect) for rect in rects)
        assert not any(
            rects[first].intersects(rects[second])
            for first in range(len(rects))
            for second in range(first + 1, len(rects))
        )
    finally:
        panel.close()
        panel.deleteLater()


def test_recovery_restore_defers_assembly_until_main_loop(
    qapp, monkeypatch, tmp_path
):
    """恢复装配延后到嵌套循环退出后：restore 返回时未装配，主循环一拍后完成。"""
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    from krok_helper.subtitle_render.project.store import (
        RecoveryCandidate, save_recovery_project,
    )

    recovery_path = (
        tmp_path / "settings" / "subtitle_render_recovery" / "untitled.yurika.recovery"
    )
    save_recovery_project(
        recovery_path,
        {
            "style": style_to_dict(Style(font_size_px=77)),
            "recovery": {
                "created_at_unix": 2.0, "snapshot_id": 2,
                "source_project_path": None,
            },
        },
    )
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw, "fluent_choice", lambda *_a, **_k: 0)
    candidate = RecoveryCandidate(
        path=recovery_path, source_project_path=None,
        created_at_unix=2.0, snapshot_id=2,
    )

    assert win._restore_recovery_candidate(candidate) is True
    assert win._style.font_size_px != 77, "restore 返回时不应已完成装配（仍在嵌套循环内）"
    qapp.processEvents()
    assert win._style.font_size_px == 77
    assert win._project_dirty is True
    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_per_slot_italic_round_trip_and_legacy_migration():
    """三槽斜体序列化往返；旧工程缺键 = 三跟随 + 原值落在日文-主文字。"""
    from krok_helper.subtitle_render.domain.models import style_from_dict

    style = Style(italic=True, latin_italic=False, ruby_italic=True, ruby_latin_italic=None)
    payload = style_to_dict(style)
    assert payload["latin_italic"] is False
    assert payload["ruby_italic"] is True
    assert payload["ruby_latin_italic"] is None
    restored = style_from_dict(payload)
    assert restored.italic == style.italic
    assert restored.latin_italic == style.latin_italic
    assert restored.ruby_italic == style.ruby_italic
    assert restored.ruby_latin_italic == style.ruby_latin_italic

    # 旧工程 payload 没有新键：三槽解析为 None（跟随），italic 原样保留。
    legacy_payload = {
        key: value
        for key, value in style_to_dict(Style(italic=True)).items()
        if key not in {"latin_italic", "ruby_italic", "ruby_latin_italic"}
    }
    legacy = style_from_dict(legacy_payload)
    assert legacy.italic is True
    assert legacy.latin_italic is None
    assert legacy.ruby_italic is None
    assert legacy.ruby_latin_italic is None


def test_per_slot_italic_effective_values_follow_stroke2_chain():
    """生效值沿描边 2 同一条跟随链：latin/ruby→主文字，ruby_latin→注音日文。"""
    from krok_helper.subtitle_render.engine.text.metrics import (
        latin_italic as latin_italic_value,
    )
    from krok_helper.subtitle_render.engine.ruby.style import (
        ruby_italic_value,
        ruby_latin_italic_value,
    )

    style = Style(italic=True)
    assert latin_italic_value(style) is True
    assert ruby_italic_value(style) is True
    assert ruby_latin_italic_value(style) is True

    style = Style(
        italic=True,
        latin_italic=False,
        ruby_italic=None,
        ruby_latin_italic=True,
    )
    assert latin_italic_value(style) is False
    # ruby 跟随主文字；ruby_latin 显式开。
    assert ruby_italic_value(style) is True
    assert ruby_latin_italic_value(style) is True

    # ruby_latin 跟随时吃注音日文的生效值（而非原始主文字值）。
    style = Style(italic=True, ruby_italic=False, ruby_latin_italic=None)
    assert ruby_latin_italic_value(style) is False


def test_source_watch_splits_disk_probe_from_qt_commit(qapp, monkeypatch, tmp_path):
    """路径探测在工作线程；QFileSystemWatcher 的提交只在 GUI 线程发生。"""
    import threading

    path = tmp_path / "watch-thread.lrc"
    path.write_text("[00:01:00]a[00:02:00]", encoding="utf-8")
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("a", 1000)], end_ms=2000)])
    runtime = SubtitleSourceWatchRuntime()
    main_thread = threading.get_ident()
    checks = []
    original_file = Path.is_file
    original_dir = Path.is_dir

    def is_file(value):
        if value == path:
            checks.append(threading.get_ident())
        return original_file(value)

    def is_dir(value):
        if value == path.parent:
            checks.append(threading.get_ident())
        return original_dir(value)

    monkeypatch.setattr(Path, "is_file", is_file)
    monkeypatch.setattr(Path, "is_dir", is_dir)
    add_paths = runtime.watcher.addPaths
    commits = []

    def add(values):
        commits.append(threading.get_ident())
        return add_paths(values)

    monkeypatch.setattr(runtime.watcher, "addPaths", add)
    key = runtime.register_baseline(path, track)
    entries = runtime.watch_entries()
    plan = mw.process_task_runner().run_blocking(
        lambda: SubtitleSourceWatchRuntime.prepare_watch_sync(entries)
    )
    runtime.apply_watch_sync(plan)
    assert checks and all(thread != main_thread for thread in checks)
    assert commits and all(thread == main_thread for thread in commits)
    assert runtime.state(key).seen_digest
    assert not runtime.state(key).digest_pending

    runtime.queue(key)
    runtime.retain_states([])
    plan = mw.process_task_runner().run_blocking(
        lambda: SubtitleSourceWatchRuntime.prepare_watch_sync(())
    )
    runtime.apply_watch_sync(plan)
    assert not runtime.pending_keys
    assert not runtime.states
    assert not runtime.watcher.files()
    runtime.shutdown()


def test_watch_sync_does_not_commit_digest_for_a_pending_change(qapp, tmp_path):
    """摘要读取期间收到的改动不能被当成「内容相同」：digest 不得落账。"""
    path = tmp_path / "pending.lrc"
    path.write_text("[00:01:00]a[00:02:00]", encoding="utf-8")
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("a", 1000)], end_ms=2000)])
    runtime = SubtitleSourceWatchRuntime()
    key = runtime.register_baseline(path, track)
    # 模拟：摘要还没算完，watcher 已经排队了一次改动。
    runtime.queue(key)
    plan = SubtitleSourceWatchRuntime.prepare_watch_sync(runtime.watch_entries())
    assert plan.digests, "worker 应读到候选摘要"
    runtime.apply_watch_sync(plan)
    assert runtime.state(key).digest_pending is True
    assert runtime.state(key).seen_digest == ""

    path.write_text("[00:03:00]a[00:04:00]", encoding="utf-8")
    parsed: list[object] = []

    def load_candidate(source_path):
        parsed.append(source_path)
        return track

    readout = read_track_source(
        path, runtime.state(key).seen_digest, load_candidate, force_parse=True
    )
    assert parsed, "排队中的改动必须真正解析一次，而不是被 digest 短路"
    assert readout.digest and readout.candidate == track
    runtime.shutdown()


def test_background_image_decodes_off_thread_exactly_once(
    qapp, monkeypatch, tmp_path
):
    import threading

    win = _make_window(qapp, monkeypatch)
    image = tmp_path / "bg-once.png"
    frame = QImage(64, 36, QImage.Format.Format_RGB32)
    frame.fill(QColor("#123456"))
    assert frame.save(str(image))
    gui_thread = threading.get_ident()
    seen: list[int] = []
    original = mw.decode_background_image

    def spy(path):
        seen.append(threading.get_ident())
        return original(path)

    monkeypatch.setattr(mw, "decode_background_image", spy)
    try:
        assert win.load_background_image(image) is True
        assert len(seen) == 1, f"同一张背景图被解码了 {len(seen)} 次"
        assert seen[0] != gui_thread
        qapp.processEvents()
        assert len(seen) == 1
    finally:
        win.close()


def test_lrc_and_sug_parsing_run_on_worker_threads(qapp, monkeypatch, tmp_path):
    import threading

    win = _make_window(qapp, monkeypatch)
    gui_thread = threading.get_ident()
    lrc = tmp_path / "worker.lrc"
    lrc.write_text("[00:01:00]a[00:02:00]\n", encoding="utf-8-sig")
    sug = tmp_path / "worker.sug"
    _save_timing_sug(sug, [("君", 1000, 1400)])

    axes_threads: list[int] = []
    whole_threads: list[tuple[Path, int]] = []
    original_axes = win._subtitle_source_loader.load_sug_axes
    original_file = win._subtitle_source_loader.load_file

    def load_axes(path, **kwargs):
        axes_threads.append(threading.get_ident())
        return original_axes(path, **kwargs)

    def load_file(path, **kwargs):
        whole_threads.append((Path(path), threading.get_ident()))
        return original_file(path, **kwargs)

    monkeypatch.setattr(win._subtitle_source_loader, "load_sug_axes", load_axes)
    monkeypatch.setattr(win._subtitle_source_loader, "load_file", load_file)
    try:
        assert win.load_from_lrc(lrc) is not None
        kra = tmp_path / "worker.kra"
        kra.write_text("[00:01.00]<00:01.00>a<00:02.00>\n", encoding="utf-8")
        assert win.load_subtitle_source(kra) is not None
        assert win.load_from_sug(sug) is not None
        # 副源添加（load_file 路径）同样走 worker 解析。
        extra = tmp_path / "extra.lrc"
        extra.write_text("[00:05:00]x[00:06:00]\n", encoding="utf-8-sig")
        assert win.add_sug_as_extra_source(extra) is not None
        assert whole_threads
        assert {path for path, _thread in whole_threads} == {lrc, kra, extra}
        assert axes_threads and all(thread != gui_thread for thread in axes_threads)
        assert all(thread != gui_thread for _path, thread in whole_threads)
    finally:
        win.close()


def test_grouped_sug_whole_track_reload_parses_off_thread(
    qapp, monkeypatch, tmp_path
):
    """整份（普通）副源的热重载也必须在 worker 解析，不能回 GUI 线程读 .sug。"""
    import threading

    sug = tmp_path / "grouped-worker.sug"
    _save_three_singer_sug(sug, [("主唱", ["a"], True), ("和声", ["b"], False)])
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw.InfoBar, "success", lambda **kwargs: None)
    monkeypatch.setattr(mw.InfoBar, "warning", lambda **kwargs: None)
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: True)
    gui_thread = threading.get_ident()
    try:
        assert win.load_or_reload_sug(sug) is not None
        # 旧版工程可额外挂同路径的整份副源，新版追加会去重。
        from krok_helper.subtitle_render.project.session import ExtraSubtitleSource
        win._extra_sources.append(ExtraSubtitleSource(
            name="整份", path=sug, track=win._subtitle_source_loader.load_sug(sug)
        ))
        _save_three_singer_sug(
            sug, [("主唱", ["a", "c"], True), ("和声", ["b"], False)]
        )
        calls: list[int] = []
        original = win._subtitle_source_loader.load_sug

        def spy(path, **kwargs):
            calls.append(threading.get_ident())
            return original(path, **kwargs)

        monkeypatch.setattr(win._subtitle_source_loader, "load_sug", spy)
        _reload_and_wait(qapp, win, win._subtitle_source_key(sug))
        assert calls, "整份副源应触发一次 load_sug"
        assert all(thread != gui_thread for thread in calls)
    finally:
        win.close()


def test_in_memory_sug_handoff_parses_off_thread(qapp, monkeypatch, tmp_path):
    import threading

    win = _make_window(qapp, monkeypatch)
    gui_thread = threading.get_ident()
    calls: list[int] = []
    expected = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("a", 1000)], end_ms=2000)]
    )

    def fake_load(project, **kwargs):
        calls.append(threading.get_ident())
        return expected

    monkeypatch.setattr(win._subtitle_source_loader, "load_sug_project", fake_load)
    try:
        assert win.load_from_sug_project(object()) is expected
        assert calls and all(thread != gui_thread for thread in calls)
    finally:
        win.close()


def test_queue_marks_digest_pending_so_a_change_is_parsed(qapp, tmp_path):
    """目录通知可以复用摘要，但不能覆盖文件通知的强制解析请求。"""
    path = tmp_path / "changed.lrc"
    path.write_text("[00:01:00]a[00:02:00]", encoding="utf-8")
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("a", 1000)], end_ms=2000)])
    runtime = SubtitleSourceWatchRuntime()
    key = runtime.register_baseline(path, track)
    runtime.watch_entries()
    plan = SubtitleSourceWatchRuntime.prepare_watch_sync(runtime.watch_entries())
    runtime.apply_watch_sync(plan)
    assert runtime.state(key).digest_pending is False
    runtime.queue(key, force_parse=False)
    assert runtime.state(key).digest_pending is False
    runtime.queue(key)
    runtime.queue(key, force_parse=False)
    assert runtime.state(key).digest_pending is True
    runtime.shutdown()

def test_probe_cancel_is_a_clean_none(qapp, monkeypatch, tmp_path):
    """用户取消媒体探测：返回 None，而不是把 _IO_CANCELED 哨兵当 MediaInfo 用。"""
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(
        win,
        "_run_cancelable_io",
        lambda work, *, label="", owner="": mw._IO_CANCELED,
    )
    try:
        assert win._probe(tmp_path / "movie.mp4", "视频") is None
    finally:
        win.close()


def test_shutdown_detaches_running_handoff_probe_thread(qapp, monkeypatch, tmp_path):
    """关窗撞上正在跑的交接探测线程：线程被接管等待，绝不运行中被析构。

    QThread 在运行中被销毁会触发 Qt 6.11 的 qFatal（进程 abort）——事件
    日志里多次 python.exe→Qt6Core.dll 0xc0000409(__fastfail 7) 崩溃的已知
    来源之一。回归钉子：``_shutdown_background_import_threads`` 对
    ``_handoff_probe_thread`` 的有界等待 + 接管（detach）路径。
    """
    import krok_helper.subtitle_render.frontend.workflow.background_tasks as bt

    win = _make_window(qapp, monkeypatch)
    started = threading.Event()
    release = threading.Event()
    load_video_calls: list[Path] = []
    monkeypatch.setattr(win, "load_video", lambda path, info=None: load_video_calls.append(path))

    def blocking_probe(_ffprobe, _path):
        started.set()
        release.wait(timeout=15)
        raise RuntimeError("probe interrupted by test")

    monkeypatch.setattr(bt, "probe_media", blocking_probe)
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"placeholder")
    thread = None
    try:
        win.load_media_async(media, as_video=True)
        assert started.wait(5.0), "handoff probe worker never started"
        thread = win._handoff_probe_thread
        assert thread is not None and thread.isRunning()

        # 探测被卡住超过关窗时限 → 有界等待后接管线程生命周期。
        win.shutdown_for_host_exit()
        assert win._handoff_probe_thread is None
        assert thread.parent() is not win, "仍挂在窗口下：窗口析构会销毁运行中的线程"
        assert thread in mw._DETACHED_THREADS
    finally:
        # 故障安全：任何断言失败也要先放行并等线程收尾，否则运行中的
        # QThread 挂在窗口下被清理钩子销毁 → qFatal 干掉整个 xdist 节点。
        release.set()
        if thread is not None:
            deadline = time.monotonic() + 10.0
            while not thread.isFinished() and time.monotonic() < deadline:
                time.sleep(0.02)
            qapp.processEvents()  # 送达迟到的 probed 结果与 deleteLater
    assert thread is not None and thread.isFinished(), "probe thread did not finish"
    # 迟到的探测结果不得再触碰已关闭的窗口。
    assert load_video_calls == []
    try:
        mw._DETACHED_THREADS.remove(thread)
    finally:
        win.deleteLater()

def test_whole_sug_tracks_expand_from_legacy_project_and_appended_source(qapp, monkeypatch, tmp_path):
    from copy import deepcopy

    path, main = tmp_path / "lyrics.sug", tmp_path / "existing.sug"
    _save_timing_sug(path, [("原", 1000, 1400)])
    _save_timing_sug(main, [("歌", 500, 900)])
    project = SugProjectParser.load(str(path))
    original = project.tracks[0]
    original.name = "原文"
    translation = deepcopy(original)
    translation.id, translation.name = "translation", "译文"
    translation.sentences[0].characters[0].char = "译"
    win = _make_window(qapp, monkeypatch)
    current = win.load_from_sug(main)
    win.add_sug_as_extra_source(path)
    win._extra_sources[0].track.lines[0].chars[0].role_label = "custom"
    project.tracks.append(translation)
    project.active_track_id = translation.id
    SugProjectParser.save(project, str(path))
    assert win.add_sug_as_extra_source(path)
    assert win._timing_track is current
    assert [s.name for s in win._extra_sources] == ["原文", "译文"]
    assert win._extra_sources[0].track.lines[0].chars[0].role_label == "custom"
    assert all(s.sug_axis_singer_ids is not None for s in win._extra_sources)

    # Old projects may identify a track by its name only. Match it even if the
    # primary has changed, retaining edits and displaying all new outputs.
    project.primary_track_id = translation.id
    SugProjectParser.save(project, str(path))
    assert win._apply_project_data({
        "subtitle_path": str(path), "subtitle_sug_axis_name": "原文",
        "char_role_labels": [["old"]], "char_role_texts": [["原"]],
    })
    assert [t.sug_source_id for t in win._all_tracks()] == [
        (project.id, t.id, None) for t in (translation, original)
    ]
    assert win._timing_track.lines[0].chars[0].text == "译"
    assert win._extra_sources[0].track.lines[0].chars[0].role_label == "old"
    assert _refresh_single_source(win, 1)
    assert win._extra_sources[0].track.lines[0].chars[0].text == "原"


def test_sug_multitrack_handoff_reload_and_append(qapp, monkeypatch, tmp_path):
    from strange_uta_game.backend.domain import AxisGroup, LyricTrack
    from krok_helper.subtitle_render.project.store import save_render_project

    path = tmp_path / "multi.sug"
    singers = [Singer(id=s, name=s, color="#ff0000", is_default=s == "a") for s in "abc"]

    def make_track(name, start):
        return LyricTrack(
            id=name, name=name,
            sentences=[Sentence(singer_id=s, characters=[
                Character(char=name, singer_id=s, timestamps=[start], check_count=1,
                          sentence_end_ts=start + 500, is_sentence_end=True)
            ]) for s in "abc"],
            axis_groups=[AxisGroup(id=name+s, name=s, singer_ids=[s]) for s in "abc"],
        )

    a, b = make_track("A", 1000), make_track("B", 91000)
    project = Project(id="P", tracks=[a, b], singers=singers, global_offset_ms=-80,
                      primary_track_id="A", active_track_id="B")
    a.visible = False
    SugProjectParser.save(project, str(path))
    win = _make_window(qapp, monkeypatch)
    monkeypatch.setattr(mw, "_sug_software_compensation_ms", lambda: 0)
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: True)
    assert win.load_from_sug_project(project)
    assert not win._referenced_subtitle_sources()
    ids = [t.sug_source_id for t in win._all_tracks()]
    assert ids == [("P", n, n+s) for n in "AB" for s in "abc"]
    assert [t.lines[0].chars[0].start_ms for t in win._all_tracks()] == [920]*3 + [90920]*3
    assert win.load_from_sug(path)
    assert [t.sug_source_id for t in win._all_tracks()] == ids
    assert [t.lines[0].chars[0].start_ms for t in win._all_tracks()] == [920]*3 + [90920]*3
    for i in (1, 4):
        win._all_tracks()[i].lines[0].chars[0].role_label = f"custom{i}"
    win._all_tracks()[4].lines[0].hidden = True
    win._all_tracks()[4].display_timing.follow_main = False
    win._all_tracks()[4].display_timing.overrides = {"line_lead_in_ms": 550}
    saved = tmp_path / "multi.yurika"
    save_render_project(saved, win._current_project_data())
    project.tracks.reverse()
    b.name = "译文"
    SugProjectParser.save(project, str(path))
    win.load_or_reload_sug(path)
    assert [s.name for s in win._extra_sources] == ["译文_a", "译文_b", "译文_c", "A_b", "A_c"]
    for i in (1, 4):
        track = next(t for t in win._all_tracks() if t.sug_source_id == ids[i])
        assert track.lines[0].chars[0].role_label == f"custom{i}"
    project.primary_track_id = b.id
    b.axis_groups[0].is_primary = False
    b.axis_groups[1].is_primary = True
    SugProjectParser.save(project, str(path))
    win.load_or_reload_sug(path)
    assert win._timing_track.sug_source_id == ids[4]
    assert win._timing_track.lines[0].chars[0].role_label == "custom4"
    assert win._timing_track.lines[0].hidden
    # Real .yurika restore, including deferred loading, must use one parse across all six slots.
    reads = []
    parse = SugProjectParser.load_with_extras

    def record_parse(filename):
        reads.append(Path(filename))
        return parse(filename)

    with monkeypatch.context() as capture:
        capture.setattr(SugProjectParser, "load_with_extras", staticmethod(record_parse))
        assert win._open_project_path(saved, confirm_discard=False)
        while win._project_deferred_loads:
            win._project_deferred_load_timer.stop()
            win._process_project_deferred_load()
    assert reads == [path]
    assert win._timing_track.sug_source_id == ids[4]
    assert win._project_document.subtitle_axis_name == "译文_b"
    assert win._timing_track.lines[0].hidden
    assert win._timing_track.display_timing.overrides == {"line_lead_in_ms": 550}
    promoted = win._current_project_data()
    assert promoted["display_timing"]["follow_main"] is False
    project.primary_track_id = a.id
    SugProjectParser.save(project, str(path))
    assert win._apply_project_data(promoted)
    assert win._timing_track.sug_source_id == ids[0]
    assert not win._timing_track.display_timing.overrides
    moved = next(t for t in win._all_tracks() if t.sug_source_id == ids[4])
    assert moved.lines[0].hidden and not win._timing_track.lines[0].hidden
    assert moved.display_timing.overrides == {"line_lead_in_ms": 550}
    for i in (1, 4):
        track = next(t for t in win._all_tracks() if t.sug_source_id == ids[i])
        assert track.lines[0].chars[0].role_label == f"custom{i}"
    other = tmp_path / "other.sug"
    _save_timing_sug(other, [("歌", 500, 1200)])
    assert win.load_from_sug(other)
    assert win._subtitle_path == other
    assert not win._extra_sources
    for _ in range(2):
        assert win.add_sug_as_extra_source(path)
        assert len(win._extra_sources) == 6
    def translation():
        return next(s.track for s in win._extra_sources if s.track.sug_source_id == ids[4])

    translation().lines[0].chars[0].role_label = "local"
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: False)
    groups = b.axis_groups
    b.axis_groups = []
    SugProjectParser.save(project, str(path))
    win.add_sug_as_extra_source(path)
    assert len(win._extra_sources) == 6
    assert translation().lines[0].chars[0].role_label == "local"
    b.axis_groups = groups
    monkeypatch.setattr(mw, "fluent_question", lambda *args, **kwargs: True)
    for track, count in [(b, 4), (a, 2)]:
        track.axis_groups.clear()
        track.name += "!"
        SugProjectParser.save(project, str(path))
        assert win.add_sug_as_extra_source(path)
        assert len(win._extra_sources) == count
        assert win._subtitle_path == other
    win._on_source_remove_requested(1)
    assert not win._extra_sources
    assert win._subtitle_path == other

def test_shutdown_detaches_running_audio_visualizer_analysis(qapp, monkeypatch, tmp_path):
    """关窗时歌曲还在做可视化分析：线程被接管，绝不随窗口在运行中析构（会 qFatal）。"""
    from krok_helper.subtitle_render.domain.audio_visualizer import AudioVisualizerConfig
    from krok_helper.subtitle_render.engine.visualizer import scene as visualizer_scene

    win = _make_window(qapp, monkeypatch)
    started = threading.Event()
    release = threading.Event()

    def blocking_prepare(*_args, **_kwargs):
        started.set()
        release.wait(timeout=15)
        return None

    monkeypatch.setattr(visualizer_scene, "prepare_visualizer_scene", blocking_prepare)
    song = tmp_path / "song.wav"
    song.write_bytes(b"placeholder")
    prepared: list[object] = []
    thread = None
    try:
        win._audio_path = song
        win._project_document.audio_visualizer = AudioVisualizerConfig(enabled=True)
        win._refresh_audio_visualizer()
        assert started.wait(5.0), "analysis worker never started"
        ((thread, _worker),) = win._audio_visualizer_tasks
        assert thread.isRunning()
        monkeypatch.setattr(win._preview_panel, "set_audio_visualizer", prepared.append)

        win.shutdown_for_host_exit()
        assert win._audio_visualizer_tasks == []
        assert thread.parent() is not win, "仍挂在窗口下：窗口析构会销毁运行中的线程"
        assert thread in mw._DETACHED_THREADS
        win._refresh_audio_visualizer()
        assert win._audio_visualizer_tasks == [], "关窗后不得再开新的分析线程"
    finally:
        # 同上：断言失败也要先放行并等线程收尾，否则会带崩整个测试进程。
        release.set()
        if thread is not None:
            assert thread.wait(10_000), "analysis thread did not finish"
            qapp.processEvents()  # 送达迟到的结果与 deleteLater
    assert prepared == [], "迟到的分析结果不得再触碰已关闭的窗口"
    try:
        mw._DETACHED_THREADS.remove(thread)
    finally:
        win.deleteLater()
