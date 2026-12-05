"""Unsupported platforms must not enter the Direct2D restart loop."""

import os
import sys
from types import SimpleNamespace

import pytest

from krok_helper.subtitle_render.frontend.preview import preview_async as pa
from krok_helper.subtitle_render.frontend.preview import preview_options as po


@pytest.mark.parametrize('backend,override,expected', [
    ('native', None, False), ('native', '1', False),
    ('skia', None, True), ('skia', '0', False), ('skia', '1', True),
])
def test_quick_presentation_default_preserves_backend_and_explicit_opt_out(monkeypatch, backend, override, expected):
    from krok_helper.subtitle_render.native.backend_selection import skia_direct_preview_requested
    monkeypatch.setenv('KROK_SUBTITLE_RENDER_BACKEND', backend)
    if override is None:
        monkeypatch.delenv('KROK_SUBTITLE_SKIA_DIRECT_PREVIEW', raising=False)
    else:
        monkeypatch.setenv('KROK_SUBTITLE_SKIA_DIRECT_PREVIEW', override)
    assert skia_direct_preview_requested() is expected


@pytest.fixture
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize('platform_name,skia,frozen,expected', [
    ('posix', False, False, False),
    ('posix', True, False, True),
    # Packaged builds ship Skia (4.5.0); an explicit choice now works there too.
    ('posix', True, True, True),
    ('nt', False, False, True),
    ('nt', False, True, True),
])
def test_gpu_platform_gate_preserves_explicit_source_skia(monkeypatch, platform_name, skia, frozen, expected):
    monkeypatch.setattr(po, 'os', SimpleNamespace(name=platform_name, environ=os.environ))
    monkeypatch.setattr(sys, 'frozen', frozen, raising=False)
    monkeypatch.setenv('KROK_SUBTITLE_RENDER_BACKEND', 'skia' if skia else 'native')
    monkeypatch.setenv('KROK_SUBTITLE_GPU_PREVIEW', '1')
    assert po.gpu_preview_supported() is expected
    assert po.gpu_preview_enabled() is expected


def test_unsupported_toggle_keeps_painter_and_reports_rejection(qapp, monkeypatch):
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg
    from krok_helper.subtitle_render.frontend.preview.preview_panel import PreviewPanel

    monkeypatch.setenv('KROK_SUBTITLE_RENDER_BACKEND', 'native')
    monkeypatch.setenv('KROK_SUBTITLE_GPU_PREVIEW', '1')
    monkeypatch.setenv('KROK_SUBTITLE_NATIVE_RENDER', '0')
    monkeypatch.setenv('KROK_SUBTITLE_ASYNC_PREVIEW', '1')
    monkeypatch.setattr(po, 'gpu_preview_supported', lambda **_: False)
    def unexpected_gpu(*args, **kwargs):
        pytest.fail('Unsupported platform started a GPU renderer')
    monkeypatch.setattr(pg, 'GpuAsyncSubtitleRenderer', unexpected_gpu)
    panel = PreviewPanel()
    try:
        renderer = panel.canvas._async_renderer
        assert isinstance(renderer, pa.AsyncSubtitleRenderer)
        for index in range(10):
            assert panel.set_gpu_preview_enabled(True) is False
            assert panel.canvas._async_renderer is renderer
            panel.canvas.set_time(index * 100)
            qapp.processEvents()
        assert panel.set_gpu_preview_enabled(False) is True
    finally:
        panel.canvas.close()
        panel.close()
        panel.deleteLater()
        qapp.processEvents()


def test_unsupported_player_does_not_offer_gpu_retry(qapp, monkeypatch):
    from PyQt6.QtWidgets import QWidget
    from krok_helper.subtitle_render.frontend.preview import player_window as pw

    monkeypatch.delenv('KROK_SUBTITLE_RENDER_BACKEND', raising=False)
    monkeypatch.setenv('KROK_SUBTITLE_NATIVE_RENDER', '0')
    monkeypatch.setattr(po, 'gpu_preview_supported', lambda **_: False)
    monkeypatch.setattr(pw, 'skia_sidecar_available', lambda: False)
    owner = QWidget()
    window = pw.PreviewPlayerWindow(owner)
    try:
        gpu_requests = []
        skia_requests = []
        window.gpuPreviewRequested.connect(lambda: gpu_requests.append(True))
        window.skiaBackendRequested.connect(lambda: skia_requests.append(True))
        for label in ('CPU', 'GPU'):
            window._set_render_backend_label(label)
            assert window._backend_label.property('backendAlert') == 'true'
            assert not window._backend_label.isEnabled()
            assert '建议切换' not in window._backend_label.text()
            assert 'Skia 后端暂不可用' in window._backend_label.text()
            assert '未找到 Skia' in window._backend_label.toolTip()
            window._backend_label.click()
            window._confirm_gpu_preview()  # Also protect programmatic requests.
        assert gpu_requests == []
        assert skia_requests == []
    finally:
        window.preview_panel.canvas.close()
        window.close()
        window.deleteLater()
        owner.deleteLater()
        qapp.processEvents()


def test_skia_backend_enable_syncs_gpu_toggles_and_fallback_preserves_persisted_preference(qapp, monkeypatch, tmp_path):
    """开启 Skia 同步开启 GPU 预览与导出；运行时回退取消勾选但不覆盖磁盘持久化偏好。"""
    from pathlib import Path
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
    from krok_helper.subtitle_render.native import skia_process

    saved_outputs: list[dict[str, object]] = []

    class Settings:
        def load(self):
            return {}

        def save(self, state):
            output = state.get("output")
            if isinstance(output, dict):
                saved_outputs.append(dict(output))

    fake_skia = tmp_path / "krok_skia_subtitle_renderer.exe"
    fake_skia.write_bytes(b"MZ")
    monkeypatch.setenv("KROK_SUBTITLE_RENDER_BACKEND", "native")
    monkeypatch.setattr(skia_process, "resolve_skia_renderer_path", lambda: fake_skia)

    window = SubtitleRenderWindow(embedded=True, settings_provider=Settings())
    try:
        preview_calls = []
        monkeypatch.setattr(
            window._preview_panel,
            "set_skia_backend_enabled",
            lambda enabled, *, gpu_enabled: preview_calls.append((enabled, gpu_enabled)) or True,
        )
        # 初始处于旧渲染器且关闭 GPU 预览与 GPU 导出
        assert not window._skia_backend_check.isChecked()
        window._gpu_preview_check.setChecked(False)
        window._gpu_export_check.setChecked(False)

        # 通过预览窗标题栏信号切换 Skia → 同时打开 GPU 预览与 GPU 导出并持久化
        window._preview_window.skiaBackendRequested.emit()
        assert window._skia_backend_check.isChecked()
        assert window._gpu_preview_check.isChecked()
        assert window._gpu_export_check.isChecked()
        assert preview_calls[-1] == (True, True)
        assert saved_outputs[-1]["use_skia_backend"] is True
        assert saved_outputs[-1]["gpu_preview_enabled"] is True
        assert saved_outputs[-1]["gpu_export_enabled"] is True

        # 运行时 Skia 回退：勾选框取消、当前导出任务随之切旧后端，但不把磁盘偏好改写为 False
        save_count_before = len(saved_outputs)
        window._preview_panel.skiaFallback.emit("Skia 预览后端启动或运行失败")
        assert not window._skia_backend_check.isChecked()
        assert len(saved_outputs) == save_count_before
        window._save_persisted_state()
        assert saved_outputs[-1]["use_skia_backend"] is True

        # 回退后再次点击预览窗黄标可重新勾回 Skia 与双 GPU 开关
        window._gpu_preview_check.setChecked(False)
        window._gpu_export_check.setChecked(False)
        window._preview_window.skiaBackendRequested.emit()
        assert window._skia_backend_check.isChecked()
        assert window._gpu_preview_check.isChecked()
        assert window._gpu_export_check.isChecked()
        assert preview_calls[-1] == (True, True)
    finally:
        window._preview_window.close()
        window.close()
        window.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("platform,target,expected_gpu", [
    ("nt", "gpu", True), ("nt", "raster", False), ("posix", "gpu", False),
])
def test_skia_preview_error_falls_back_to_the_old_renderer(monkeypatch, platform, target, expected_gpu):
    """Skia 预览失败时自动改用旧渲染器：Windows 保持 GPU（D2D），其他平台回到 Painter。"""
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg

    calls, emitted = [], []
    view = SimpleNamespace(
        _use_skia_backend=True,
        _async_renderer=SimpleNamespace(selection=SimpleNamespace(target=target)),
        sender=lambda: None,
        _note_frame_delivered=lambda: None,
        set_skia_backend_enabled=lambda enabled, *, gpu_enabled: calls.append((enabled, gpu_enabled)),
        render_backend_label=lambda: "label",
        renderBackendChanged=SimpleNamespace(emit=lambda _label: None),
        gpuFallback=SimpleNamespace(emit=emitted.append),
    )
    monkeypatch.setattr(pg.os, "name", platform)
    pg.PreviewGraphicsView._on_skia_error(view, "原因")
    assert calls == [(False, expected_gpu)]
    assert emitted and "已自动改用旧渲染器" in emitted[0] and "原因" in emitted[0]


def test_skia_preview_error_distinguishes_startup_failure_from_unsupported(monkeypatch, caplog):
    """启动/权限故障与工程不支持使用各自准确的提示文案，且必须写入日志。"""
    import logging
    from krok_helper.subtitle_render.frontend.preview import preview_graphics as pg

    def run_case(reason: str) -> str:
        emitted = []
        view = SimpleNamespace(
            _use_skia_backend=True,
            _async_renderer=SimpleNamespace(selection=SimpleNamespace(target="gpu")),
            sender=lambda: None,
            _note_frame_delivered=lambda: None,
            set_skia_backend_enabled=lambda enabled, *, gpu_enabled: None,
            render_backend_label=lambda: "label",
            renderBackendChanged=SimpleNamespace(emit=lambda _label: None),
            gpuFallback=SimpleNamespace(emit=emitted.append),
        )
        pg.PreviewGraphicsView._on_skia_error(view, reason)
        return emitted[0]

    with caplog.at_level(logging.WARNING):
        startup_msg = run_case("Skia 后端启动失败：[WinError 5] 拒绝访问")
        unsupported_msg = run_case("Skia 字幕渲染失败：Skia 暂不支持当前工程：rtl")
    assert "启动或运行失败" in startup_msg and "安全软件" in startup_msg
    assert "Skia 暂不支持当前工程" not in startup_msg
    assert "Skia 暂不支持当前工程" in unsupported_msg
    assert any("Skia 预览出错，自动切换旧渲染器" in rec.message for rec in caplog.records)

    from PyQt6.QtCore import QTranslator
    from krok_helper import localization
    from krok_helper.subtitle_render.frontend.preview.skia_async import SkiaPreviewError
    from krok_helper.subtitle_render.native.backend import NativeRendererError, NativeRendererProcess
    from krok_helper.subtitle_render.native.skia_backend import SkiaSceneUnsupportedError
    from scripts.build_workbench_translations import CATALOG_DIR

    native_error = "Skia 图片导唱符几何无效：路径{song}"
    process = NativeRendererProcess(sys.executable)
    with pytest.raises(NativeRendererError) as failure:
        process._expect_ok({"ok": False, "error": native_error})
    for code, category, detail in (
        ("en_US", "Skia does not support this project", "Invalid image cue geometry"),
        ("ja_JP", "Skiaが未対応", "画像ガイドの形状が無効"),
    ):
        qm = QTranslator()
        assert qm.load(str(CATALOG_DIR / f"workbench.{code}.qm"))
        monkeypatch.setattr(localization, "_catalog", qm)
        message = run_case(SkiaPreviewError("", SkiaSceneUnsupportedError(failure.value.args[0])))
        assert category in message and detail in message and "路径{song}" in message


def test_sidecar_start_retries_transient_winerror5_and_wraps_final_failure(tmp_path, monkeypatch, caplog):
    """Windows 杀软短暂锁定触发 WinError 5 时自动重试；持续失败包装为 NativeRendererLaunchError。"""
    import logging
    from krok_helper.subtitle_render.native import backend as nb

    exe = tmp_path / "krok_skia_subtitle_renderer.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(nb.os, "name", "nt")
    from krok_helper.subtitle_render.native import sidecar

    monkeypatch.setattr(sidecar, "_LAUNCH_RETRY_DELAYS_S", (0.0, 0.0))

    attempts = {"count": 0}

    def fail_then_succeed(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            err = PermissionError(13, "拒绝访问")
            err.winerror = 5
            raise err
        raise FileNotFoundError("stop-after-retry")

    monkeypatch.setattr(nb.subprocess, "Popen", fail_then_succeed)
    proc = nb.NativeRendererProcess(executable_path=exe)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(nb.NativeRendererLaunchError) as caught:
            proc.start()
    assert attempts["count"] == 2
    assert isinstance(caught.value, nb.NativeRendererError)
    assert any("重试" in rec.message for rec in caplog.records)

    # 持续 WinError 5 时重试耗尽后给出明确的白名单提示
    always_denied = {"count": 0}

    def always_winerror5(*args, **kwargs):
        always_denied["count"] += 1
        err = PermissionError(13, "拒绝访问")
        err.winerror = 5
        raise err

    monkeypatch.setattr(nb.subprocess, "Popen", always_winerror5)
    proc2 = nb.NativeRendererProcess(executable_path=exe)
    with caplog.at_level(logging.ERROR):
        with pytest.raises(nb.NativeRendererLaunchError, match="白名单") as caught2:
            proc2.start()
    assert always_denied["count"] == 3
    assert isinstance(caught2.value.__cause__, PermissionError)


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


def test_skia_configure_does_not_misclassify_timeout_as_scene_unsupported(tmp_path, monkeypatch):
    """configure 等待超时/进程退出属于运行故障，不应被包装成 SkiaSceneUnsupportedError。"""
    from krok_helper.subtitle_render.native import skia_backend as sb
    from krok_helper.subtitle_render.native import skia_scene as ss
    from krok_helper.subtitle_render.native.backend import NativeRendererTimeoutError

    exe = tmp_path / "krok_skia_subtitle_renderer.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(ss, "prepare_skia_scene_ir", lambda *a, **k: {"skia_layout": {"metrics_identity": "m1"}})

    proc = sb.SkiaRendererProcess(exe)
    monkeypatch.setattr(proc, "_send", lambda payload: None)
    monkeypatch.setattr(
        proc,
        "_read_until_event",
        lambda *a, **k: (_ for _ in ()).throw(NativeRendererTimeoutError("timed out")),
    )
    with pytest.raises(NativeRendererTimeoutError):
        proc.configure(object(), object(), width=640, height=360, fps=60)

    monkeypatch.setattr(
        proc,
        "_read_until_event",
        lambda *a, **k: {"ok": False, "event": "error", "error": "unsupported feature"},
    )
    with pytest.raises(sb.SkiaSceneUnsupportedError, match="无法配置"):
        proc.configure(object(), object(), width=640, height=360, fps=60)


def test_skia_async_retries_transient_launch_failure_and_logs(qapp, monkeypatch, caplog):
    """SkiaAsyncSubtitleRenderer 对瞬时启动故障重试一次，彻底失败时记错误日志并上报。"""
    import logging
    import time
    from krok_helper.subtitle_render.frontend.preview import skia_async as sa
    from krok_helper.subtitle_render.native.backend import NativeRendererLaunchError

    monkeypatch.setattr(sa, "_TRANSIENT_RETRY_DELAY_S", 0.01)
    starts = {"count": 0}

    class FakeSkiaProcess:
        def __init__(self, *args, **kwargs):
            self.process_id = None
            self.executable_path = "fake-skia.exe"
            self.skia_info = {}

        def start(self):
            starts["count"] += 1
            raise NativeRendererLaunchError("无法启动字幕渲染进程（[WinError 5] 拒绝访问）")

        def close(self):
            pass

        def abort(self, **kwargs):
            pass

    monkeypatch.setattr(sa, "SkiaRendererProcess", FakeSkiaProcess)
    renderer = sa.SkiaAsyncSubtitleRenderer(640, 360, gpu_enabled=True)
    errors = []
    renderer.renderError.connect(errors.append)
    try:
        with caplog.at_level(logging.WARNING):
            renderer.set_state(object(), object())
            renderer.request(0)
            deadline = time.monotonic() + 5.0
            while not errors and time.monotonic() < deadline:
                qapp.processEvents()
                time.sleep(0.01)
        assert starts["count"] == 2
        assert errors and errors[0].startswith("Skia 后端启动失败：")
        assert any("瞬时失败" in rec.message for rec in caplog.records)
        assert any("Skia 预览失败" in rec.message for rec in caplog.records)
    finally:
        renderer.stop()
        qapp.processEvents()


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


def test_live_player_language_preserves_media_and_transport(qapp):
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
        window.set_media_title(Path("字幕视频预览"))
        bar.set_duration(8000)
        bar.set_time(1250)
        bar.set_volume(36)
        bar.set_preview_quality("low")
        quality_changes = QSignalSpy(bar.previewQualityChanged)
        volume_changes = QSignalSpy(bar.previewVolumeChanged)
        for code, title, quality in (
            ("en_US", "Subtitle preview", "Fast (¼)"),
            ("ja_JP", "字幕プレビュー", "軽量（¼）"),
        ):
            apply_language(code)
            window.retranslate_ui()
            assert window.windowTitle() == title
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
