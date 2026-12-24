"""Skia preview platform switches, GPU→Raster fallback and font preparation."""

import os
import sys
from types import SimpleNamespace

import pytest

from krok_helper.subtitle_render.frontend.preview import preview_options as po


@pytest.mark.parametrize('override,expected', [(None, True), ('0', False), ('1', True)])
def test_quick_presentation_default_and_explicit_opt_out(monkeypatch, override, expected):
    from krok_helper.subtitle_render.native.backend_selection import skia_direct_preview_requested
    if override is None:
        monkeypatch.delenv('KROK_SUBTITLE_SKIA_DIRECT_PREVIEW', raising=False)
    else:
        monkeypatch.setenv('KROK_SUBTITLE_SKIA_DIRECT_PREVIEW', override)
    assert skia_direct_preview_requested() is expected


@pytest.fixture
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize('override,expected', [(None, True), ('1', True), ('0', False)])
def test_gpu_preview_defaults_on_and_env_can_turn_it_off(monkeypatch, override, expected):
    if override is None:
        monkeypatch.delenv('KROK_SUBTITLE_GPU_PREVIEW', raising=False)
    else:
        monkeypatch.setenv('KROK_SUBTITLE_GPU_PREVIEW', override)
    assert po.gpu_preview_enabled() is expected


def test_player_only_offers_gpu_retry_for_skia_raster(qapp):
    from PyQt6.QtWidgets import QWidget
    from krok_helper.subtitle_render.frontend.preview import player_window as pw

    owner = QWidget()
    window = pw.PreviewPlayerWindow(owner)
    try:
        gpu_requests = []
        window.gpuPreviewRequested.connect(lambda: gpu_requests.append(True))
        window._set_render_backend_label('Skia Vulkan GPU')
        assert window._backend_label.property('backendAlert') == 'false'
        assert not window._backend_label.isEnabled()
        window._confirm_gpu_preview()  # Also protect programmatic requests.
        assert gpu_requests == []

        window._set_render_backend_label('Skia Raster CPU')
        assert window._backend_label.property('backendAlert') == 'true'
        assert window._backend_label.isEnabled()
        assert '建议开启 GPU' in window._backend_label.text()
    finally:
        window.preview_panel.canvas.close()
        window.close()
        window.deleteLater()
        owner.deleteLater()
        qapp.processEvents()


def test_retired_skia_switch_is_hidden_and_runtime_gpu_fallback_keeps_the_preference(qapp, monkeypatch, tmp_path):
    """旧的「使用 Skia 后端」/ G6 开关已移除：旧偏好随保存清除；GPU 预览运行时改用 Raster 不改写磁盘选择。"""
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
    from krok_helper.subtitle_render.native import skia_process

    saved_outputs: list[dict[str, object]] = []

    class Settings:
        def load(self):
            return {"output": {"use_skia_backend": False, "gpu_direct_present": True, "render_workers": 8}}

        def save(self, state):
            output = state.get("output")
            if isinstance(output, dict):
                saved_outputs.append(dict(output))

    fake_skia = tmp_path / "krok_skia_subtitle_renderer.exe"
    fake_skia.write_bytes(b"MZ")
    monkeypatch.setattr(skia_process, "resolve_skia_renderer_path", lambda: fake_skia)

    window = SubtitleRenderWindow(embedded=True, settings_provider=Settings())
    try:
        assert not hasattr(window, "_skia_backend_check")
        assert not hasattr(window, "_gpu_direct_check")
        assert window._retired_skia_preference_notice is True

        window._gpu_preview_check.setChecked(True)
        window._save_persisted_state()
        for retired in ("use_skia_backend", "gpu_direct_present", "render_workers"):
            assert retired not in saved_outputs[-1]
        assert saved_outputs[-1]["gpu_preview_enabled"] is True

        # Skia GPU 预览故障后预览已改用 Raster：勾选框同步取消，但磁盘仍保留 GPU 预览。
        window._preview_panel.skiaFallback.emit("Skia GPU 预览启动或运行失败")
        assert not window._gpu_preview_check.isChecked()
        window._save_persisted_state()
        assert saved_outputs[-1]["gpu_preview_enabled"] is True

        # 用户之后手动切换，以手动选择为准。
        window._gpu_preview_check.setChecked(True)
        window._gpu_preview_check.setChecked(False)
        window._save_persisted_state()
        assert saved_outputs[-1]["gpu_preview_enabled"] is False
    finally:
        window._preview_window.close()
        window.close()
        window.deleteLater()
        qapp.processEvents()


def _skia_error_view(target, emitted, fallbacks, switches, *, switched=True):
    from types import SimpleNamespace

    return SimpleNamespace(
        _async_renderer=SimpleNamespace(selection=SimpleNamespace(target=target)),
        sender=lambda: None,
        _note_frame_delivered=lambda: None,
        set_gpu_preview_enabled=lambda enabled: switches.append(enabled) or switched,
        render_backend_label=lambda: "label",
        renderBackendChanged=SimpleNamespace(emit=lambda _label: None),
        gpuFallback=SimpleNamespace(emit=emitted.append),
        skiaFallback=SimpleNamespace(emit=fallbacks.append),
    )


@pytest.mark.parametrize("target,switched", [("gpu", True), ("raster", False)])
def test_skia_preview_error_switches_gpu_to_raster_and_never_to_the_old_renderer(target, switched):
    """Skia GPU 预览故障改用 Skia Raster；Raster 自身出错只告知用户，不切旧渲染器。"""
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg

    emitted, fallbacks, switches = [], [], []
    view = _skia_error_view(target, emitted, fallbacks, switches)
    pg.PreviewGraphicsView._on_skia_error(view, "原因")
    assert switches == ([False] if switched else [])
    assert bool(fallbacks) is switched
    assert emitted and "原因" in emitted[0] and "旧渲染器" not in emitted[0]
    assert ("已改用 Skia CPU" in emitted[0]) is switched


def test_skia_sidecar_uses_relaxed_startup_and_configure_timeouts(tmp_path):
    """Skia sidecar 即使 response_timeout_s=5，启动/Vulkan 握手/配置也保留宽松超时。"""
    from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
    from krok_helper.subtitle_render.native.skia_process import (
        SKIA_CONFIGURE_TIMEOUT_S,
        SKIA_GPU_SELECT_TIMEOUT_S,
        SKIA_METRICS_TIMEOUT_S,
        SKIA_STARTUP_TIMEOUT_S,
    )
    from krok_helper.subtitle_render.native.skia_text import SkiaTextMetricsProcess

    exe = tmp_path / "krok_skia_subtitle_renderer.exe"
    exe.write_bytes(b"MZ")
    renderer = SkiaRendererProcess(exe, response_timeout_s=5.0)
    assert renderer.response_timeout_s == 5.0
    assert renderer.startup_timeout_s == SKIA_STARTUP_TIMEOUT_S >= 15.0
    assert renderer.gpu_configure_timeout_s == SKIA_GPU_SELECT_TIMEOUT_S >= 30.0
    assert renderer.configure_timeout_s == SKIA_CONFIGURE_TIMEOUT_S >= 30.0

    metrics = SkiaTextMetricsProcess(exe)
    assert metrics.startup_timeout_s == SKIA_STARTUP_TIMEOUT_S
    assert metrics.configure_timeout_s == SKIA_METRICS_TIMEOUT_S >= 15.0


def test_skia_missing_font_fallback_prepares_on_gui_and_resolves_on_worker(qapp, tmp_path, monkeypatch, caplog):
    """找不到工程字体时，GUI 线程选定回退字体，worker 线程只读缓存且不崩溃。"""
    import logging
    from concurrent.futures import ThreadPoolExecutor
    from krok_helper.subtitle_render.engine.text import font_weight as fw
    from krok_helper.subtitle_render.native import skia_font_aliases as sfa
    from krok_helper.subtitle_render.native import skia_fonts as sf
    from krok_helper.subtitle_render.engine.text.weight_resolver import FontRequest, ResolvedFontInstance

    fake_otf = tmp_path / "fallback.otf"
    fake_otf.write_bytes(b"OTTO-fallback-bytes")
    missing_name = "NonExistent Missing Font 9999"
    fallback_name = "Installed Fallback Gothic"

    def fake_resolve(family, weight, italic=False, stretch_pct=100):
        gen = sfa.capabilities_generation()
        req = FontRequest(family=str(family), weight=int(weight), italic=bool(italic))
        if family == fallback_name:
            inst = ResolvedFontInstance(
                requested=req,
                family=fallback_name,
                face_weight=int(weight),
                reason="exact",
                generation=gen,
                resource_path=str(fake_otf),
            )
        else:
            inst = ResolvedFontInstance(
                requested=req,
                family=str(family),
                face_weight=int(weight),
                reason="missing_family",
                generation=gen,
                resource_path="",
            )
        fw._RESOURCE_GENERATION = gen
        fw._RESOURCE_INSTANCES[(gen, family, int(weight), bool(italic), int(stretch_pct))] = inst
        return inst

    monkeypatch.setattr(sfa, "verify_alias", lambda _family: None)
    monkeypatch.setattr(sfa, "_fallback_candidates", lambda _family: [fallback_name])
    monkeypatch.setattr(sfa, "resolve_font_instance", fake_resolve)
    monkeypatch.setattr(sf, "resolve_font_instance", fake_resolve)
    with sfa._LOCK:
        sfa._ALIASES.clear()
        sfa._MISSING_FALLBACKS.clear()
        sfa._LOGGED_FALLBACKS.clear()

    with caplog.at_level(logging.WARNING):
        gui_inst = sfa.gui_font_instance(missing_name, 700, False, resolve=fake_resolve)
    assert gui_inst.family == fallback_name and gui_inst.resource_path == str(fake_otf)
    assert any("已自动回退使用" in rec.message and missing_name in rec.message for rec in caplog.records)

    # Worker 线程必须只读 prepared 缓存（绝不调 resolve_font_instance），同样拿到回退字体。
    monkeypatch.setattr(sf, "resolve_font_instance", lambda *a, **k: pytest.fail("worker called Qt font discovery"))
    resolver = sf.SkiaFontResolver()
    style = SimpleNamespace(font_family=missing_name, font_weight=700, italic=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        resource, _opts = pool.submit(resolver, style).result(timeout=10)
    assert resource["path"] == str(fake_otf)
    assert resolver.missing_fallbacks == {missing_name: fallback_name}


def test_opentype_family_names_decodes_mac_japanese_and_wws_records(tmp_path):
    """MacJapanese (platform=1, encoding=1, Shift-JIS) 与 WWS(21) 族名都能被正确解码。"""
    from fontTools.ttLib import TTFont
    from skia_text_fixture import make_font
    from krok_helper.subtitle_render.n3.font_catalog import opentype_family_names

    font_path = make_font(tmp_path / "ud-jp.ttf", family="UD Digi Kyokasho N-B")
    with TTFont(font_path) as font:
        # 仅写入 MacJapanese (platform=1, enc=1, lang=11) 与 WWS(21) 记录
        font["name"].setName("UD デジタル 教科書体 N-B", 1, 1, 1, 0x000B)
        font["name"].setName("UD デジタル 教科書体 N-B WWS", 21, 3, 1, 0x0411)
        table = font["name"].compile(font)
    decoded = opentype_family_names(table)
    assert "UD Digi Kyokasho N-B" in decoded
    assert "UD デジタル 教科書体 N-B" in decoded
    assert "UD デジタル 教科書体 N-B WWS" in decoded


def test_macos_non_authoritative_catalog_resolves_japanese_alias_and_skips_hidden_fonts(
    qapp, tmp_path, monkeypatch
):
    """macOS 非权威 Qt 目录可经 OpenType name 表解析日文别名（含空白差异与粗体专族），且跳过 .SF* 隐藏字体。"""
    from types import MappingProxyType
    from fontTools.ttLib import TTFont
    from skia_text_fixture import make_font
    from krok_helper.subtitle_render.n3 import font_catalog as fc

    font_nb = make_font(tmp_path / "nb.ttf", family="UD Digi Kyokasho N-B")
    with TTFont(font_nb) as font:
        font["name"].setName("UD デジタル 教科書体 N-B", 1, 1, 1, 0x000B)
        nb_table = font["name"].compile(font)
    font_nkb = make_font(tmp_path / "nkb.ttf", family="UD Digi Kyokasho NK-B")
    with TTFont(font_nkb) as font:
        font["name"].setName("UD デジタル 教科書体 NK-B", 1, 3, 1, 0x0411)
        nkb_table = font["name"].compile(font)

    probed_families = []

    class FakeRawFont:
        def __init__(self, table: bytes | None):
            self._table = table

        def isValid(self) -> bool:
            return self._table is not None

        def fontTable(self, tag):
            return self._table or b""

    def fake_from_font(font):
        fam = font.family()
        probed_families.append((fam, font.styleName()))
        if fam == "UD Digi Kyokasho N-B":
            # 模拟 macOS Bold-only 族：默认 styleName='' 返回无效/替身，指定 'Bold' 才返回真实 face
            return FakeRawFont(nb_table if font.styleName() == "Bold" else None)
        if fam == "UD Digi Kyokasho NK-B":
            return FakeRawFont(nkb_table)
        return FakeRawFont(None)

    catalog = fc.N3FontCatalog(
        families=("UD Digi Kyokasho N-B", "UD Digi Kyokasho NK-B"),
        aliases=MappingProxyType(
            {
                "ud digi kyokasho n-b": "UD Digi Kyokasho N-B",
                "ud digi kyokasho nk-b": "UD Digi Kyokasho NK-B",
            }
        ),
        authoritative=False,
        family_aliases=MappingProxyType(
            {
                "ud digi kyokasho n-b": ("UD Digi Kyokasho N-B",),
                "ud digi kyokasho nk-b": ("UD Digi Kyokasho NK-B",),
            }
        ),
        qt_families=MappingProxyType(
            {
                "ud digi kyokasho n-b": "UD Digi Kyokasho N-B",
                "ud digi kyokasho nk-b": "UD Digi Kyokasho NK-B",
            }
        ),
    )

    fc.invalidate_n3_font_caches()
    monkeypatch.setattr(fc, "get_n3_font_catalog", lambda: catalog)
    monkeypatch.setattr(
        fc.QFontDatabase,
        "families",
        staticmethod(lambda: [".AppleSystemUIFont", "UD Digi Kyokasho N-B", "UD Digi Kyokasho NK-B"]),
    )
    monkeypatch.setattr(
        fc.QFontDatabase,
        "styles",
        staticmethod(lambda fam: ["Bold"] if fam == "UD Digi Kyokasho N-B" else ["Regular"]),
    )
    monkeypatch.setattr(fc.QRawFont, "fromFont", staticmethod(fake_from_font))
    try:
        # 精确 MacJapanese 别名 + 空格变体都能命中对应英文字体，且 N-B 与 NK-B 互不串台
        assert fc.canonicalize_n3_font_family("UD デジタル 教科書体 N-B") == "UD Digi Kyokasho N-B"
        assert fc.canonicalize_n3_font_family("UDデジタル教科書体 N-B") == "UD Digi Kyokasho N-B"
        assert fc.canonicalize_n3_font_family("UD デジタル 教科書体 NK-B") == "UD Digi Kyokasho NK-B"
        assert fc.resolve_qt_font_family("UD デジタル 教科書体 N-B") == "UD Digi Kyokasho N-B"
        # 不存在的字体绝不被误匹配
        assert fc.canonicalize_n3_font_family("Completely Missing Font") is None
        # .AppleSystemUIFont 隐藏字体绝不被探测
        assert all(fam != ".AppleSystemUIFont" for fam, _ in probed_families)
    finally:
        fc.invalidate_n3_font_caches()


def test_manual_preview_batches_edits_and_preserves_last_frame(qapp, monkeypatch):
    from dataclasses import replace
    from PyQt6.QtGui import QImage
    from PyQt6.QtWidgets import QWidget
    from krok_helper.subtitle_render.domain.models import Style
    from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingLine, TimingChar
    from krok_helper.subtitle_render.frontend.preview.player_window import PreviewPlayerWindow

    owner = QWidget()
    window = PreviewPlayerWindow(owner)
    panel = window.preview_panel
    canvas = panel.canvas
    worker = canvas._async_renderer
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("A", 100)], end_ms=500)])
    try:
        panel.set_track(track)
        frame = QImage(4, 4, QImage.Format.Format_ARGB32)
        frame.fill(0xff443322)
        worker.frame_ready.emit(frame, 0)
        qapp.processEvents()
        assert panel.current_subtitle_frame() == frame
        assert window.live_preview()
        window._live_preview_check.click()
        calls = []
        original = worker.set_state

        def capture(*args, **kwargs):
            calls.append(args)
            original(*args, **kwargs)

        monkeypatch.setattr(worker, "set_state", capture)
        worker.requests.clear()
        style = Style()
        for size in range(40, 80):
            style = replace(style, font_size_px=size)
            panel.set_style(style)
            panel.set_track(track)
            panel.set_extra_tracks([track])
            panel.set_duration(1000 + size)
        panel.set_time(340)
        panel.set_output_size(1280, 720)
        worker.frame_ready.emit(QImage(8, 8, QImage.Format.Format_ARGB32), 340)
        qapp.processEvents()
        assert not calls and not worker.requests
        assert panel.current_subtitle_frame() == frame
        assert canvas.preview_pending and not window._pending_button.isHidden()
        window._pending_button.click()
        assert len(calls) == 1 and worker.requests == [340]
        assert worker.state[:3] == (track, style, [track])
        assert worker.state[3]["duration_ms"] == 1079
        assert worker.target[:2] == (1280, 720)
        assert not canvas.preview_pending and window._pending_button.isHidden()
        panel.set_style(Style())
        window._refresh_button.click()
        assert len(calls) == 2 and not window.live_preview()
        panel.set_track(track)
        panel.set_playing(True)
        assert len(calls) == 3 and not canvas.preview_pending
        panel.set_playing(False)
        panel.set_track(track)
        assert canvas.preview_pending
        window._live_preview_check.click()
        assert len(calls) == 4 and not canvas.preview_pending and window.live_preview()
        window.set_live_preview(False)
        panel.set_style(style)
        panel.set_track(None)
        assert not canvas.preview_pending and worker.state[0] is None
    finally:
        window.shutdown()
        owner.deleteLater()


def test_manual_preview_f5_flushes_editor_debounce_and_saves_only_local_preference(qapp, monkeypatch):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from krok_helper.subtitle_render.domain.timing import TimingTrack
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow

    class Settings:
        data = {"output": {"live_preview": False}}

        def load(self):
            return dict(self.data)

        def save(self, data):
            self.data = dict(data)

    provider = Settings()
    owner = SubtitleRenderWindow(embedded=True, settings_provider=provider)
    window = owner._preview_window
    try:
        assert not window.live_preview()
        owner._loading_project = True
        owner._apply_output_settings({"live_preview": True})
        owner._loading_project = False
        assert not window.live_preview()
        window._live_preview_check.click()
        assert provider.data["output"]["live_preview"] is True
        window._live_preview_check.click()
        assert provider.data["output"]["live_preview"] is False
        assert not owner._project_dirty
        assert "live_preview" not in owner._current_project_data()["output"]
        owner.show()
        owner._nav_btns["preview"].click()
        owner.activateWindow()
        spin = owner._property_panel._font_size_spin
        spin.setFocus()
        qapp.processEvents()
        canvas = owner._preview_panel.canvas
        owner._preview_panel.set_track(TimingTrack())
        submissions = []
        monkeypatch.setattr(canvas, "_refresh_async_state", lambda: submissions.append(canvas._style))
        spin.setValue(97)
        assert owner._preview_style_refresh_timer.isActive()
        QTest.keyClick(spin, Qt.Key.Key_F5)
        QTest.qWait(210)
        assert [style.font_size_px for style in submissions] == [97]
        assert not canvas.preview_pending and not window.live_preview()
        spin.setValue(98)
        owner._transport_bar.set_duration(1000)
        owner._transport_bar.play()
        owner._transport_bar.pause()
        assert [style.font_size_px for style in submissions] == [97, 98]
        assert not window.live_preview()
    finally:
        owner.shutdown_for_host_exit()
        owner.deleteLater()


def test_live_player_language_preserves_media_and_transport(qapp):
    from qfluentwidgets import CheckBox
    from pathlib import Path
    from PyQt6.QtTest import QSignalSpy
    from PyQt6.QtWidgets import QWidget
    from krok_helper import localization
    from krok_helper.localization import apply_language
    from krok_helper.subtitle_render.frontend.preview.player_window import PreviewPlayerWindow

    previous = localization._choice or "zh_CN"
    apply_language("zh_CN")
    owner = QWidget()
    window = PreviewPlayerWindow(owner)
    bar = window.transport_bar
    try:
        assert isinstance(window._live_preview_check, CheckBox)
        window.set_media_title(Path("字幕视频预览"))
        bar.set_duration(8000)
        bar.set_time(1250)
        bar.set_volume(36)
        bar.set_preview_quality("low")
        window.set_live_preview(False)
        mode_changes = QSignalSpy(window.livePreviewChanged)
        quality_changes = QSignalSpy(bar.previewQualityChanged)
        volume_changes = QSignalSpy(bar.previewVolumeChanged)
        for code, title, quality in (
            ("en_US", "Subtitle preview", "Fast (¼)"),
            ("ja_JP", "字幕プレビュー", "軽量（¼）"),
        ):
            apply_language(code)
            window.retranslate_ui()
            assert window.windowTitle() == title
            assert window._live_preview_check.text() == (
                "Live preview" if code == "en_US" else "リアルタイムプレビュー"
            )
            assert not window.live_preview() and not len(mode_changes)
            assert "F5" in window._refresh_button.toolTip()
            assert window._title_label.text() == "字幕视频预览"
            assert bar.current_time_ms == 1250
            assert bar._volume_slider.value() == 36
            assert bar.preview_quality() == "low"
            assert bar._preview_quality_combo.currentText() == quality
            assert bar._volume_slider.toolTip().endswith("36%")
        assert len(quality_changes) == len(volume_changes) == 0
    finally:
        apply_language(previous)
        window.shutdown()
        owner.close()
        owner.deleteLater()


def test_renderer_override_for_another_cpu_is_ignored(tmp_path, monkeypatch) -> None:
    """A source checkout's x64 override must not break an installed ARM64 package."""
    from krok_helper.subtitle_render.native import backend_selection

    def program(name: str, machine: int):
        path = tmp_path / name
        path.write_bytes(b"MZ".ljust(60, b"\0") + (64).to_bytes(4, "little")
                         + b"PE\0\0" + machine.to_bytes(2, "little"))
        return path

    x64, arm64 = program("x64.exe", 0x8664), program("arm64.exe", 0xAA64)
    monkeypatch.setattr(backend_selection.sys, "platform", "win32")
    for process, own, foreign in (("arm64", arm64, x64), ("x64", x64, arm64)):
        monkeypatch.setattr(backend_selection, "process_arch", lambda: process)
        monkeypatch.setenv("KROK_SUBTITLE_SKIA_RENDERER", str(own))
        assert backend_selection.skia_renderer_override() == own
        monkeypatch.setenv("KROK_SUBTITLE_SKIA_RENDERER", str(foreign))
        assert backend_selection.skia_renderer_override() is None
    # A missing file is still reported to the user instead of being replaced.
    monkeypatch.setenv("KROK_SUBTITLE_SKIA_RENDERER", str(tmp_path / "missing.exe"))
    assert backend_selection.skia_renderer_override() == tmp_path / "missing.exe"
