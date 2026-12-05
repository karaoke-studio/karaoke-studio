from __future__ import annotations

import os
from pathlib import Path
import stat
import sys
import textwrap

import pytest

from krok_helper.subtitle_render.domain.models import (
    Style,
    TimingChar,
    TimingLine,
    TimingTrack,
    TimingTrackMeta,
)
from krok_helper.subtitle_render.native.protocol import track_to_ir


def _native_cmake_source() -> str:
    root = Path("native/subtitle_renderer")
    parts = [root / "CMakeLists.txt", *sorted((root / "cmake").glob("*.cmake"))]
    return "\n".join(path.read_text(encoding="utf-8") for path in parts)


def test_native_signal_state_is_backend_independent_contract():
    header_source = Path(
        "native/subtitle_renderer/src/effects/signal_state.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/effects/signal_state.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = _native_cmake_source()

    for contract in (
        "struct VolumeSignalGeometry",
        "struct VolumeSignalState",
        "struct ShapeSignalGeometry",
        "struct ShapeSignalState",
        "VolumeSignalGeometry volumeSignalGeometry(",
        "VolumeSignalState volumeSignalState(",
        "ShapeSignalGeometry shapeSignalGeometry(",
        "ShapeSignalState shapeSignalState(",
    ):
        assert contract in header_source
    for platform_detail in ("ID2D1", "DWRITE_", "Microsoft::WRL", "windows.h"):
        assert platform_detail not in header_source
        assert platform_detail not in implementation_source
    assert "src/effects/signal_state.cpp" in cmake_source


def test_native_text_semantics_is_backend_independent_contract():
    header_source = Path(
        "native/subtitle_renderer/src/backends/text_semantics.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/text_semantics.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = _native_cmake_source()

    for contract in (
        "bool isLatinText(",
        "bool rubyAutoCenterLayout(",
        "bool isWhitespaceText(",
        "bool verticalRotates(",
        "std::pair<float, float> verticalGlyphOffset(",
    ):
        assert contract in header_source
        assert contract in implementation_source
    for platform_detail in ("ID2D1", "DWRITE_", "Microsoft::WRL", "windows.h"):
        assert platform_detail not in header_source
        assert platform_detail not in implementation_source
    assert "src/backends/text_semantics.cpp" in cmake_source


def test_native_render_model_breaks_protocol_backend_dependency_cycle():
    model_source = "\n".join(p.read_text(encoding="utf-8") for p in
                             Path("native/subtitle_renderer/src/model").glob("*.h"))
    backend_source = Path(
        "native/subtitle_renderer/src/backends/render_backend.h"
    ).read_text(encoding="utf-8")
    config_source = Path(
        "native/subtitle_renderer/src/protocol/render_config.h"
    ).read_text(encoding="utf-8")
    signal_source = Path(
        "native/subtitle_renderer/src/effects/signal_state.h"
    ).read_text(encoding="utf-8")

    for contract in (
        "struct BackendCaps",
        "struct ProbeResult",
        "struct TextStyle",
        "struct RenderScene",
        "struct BackendDiagnostics",
        "class BackendError",
    ):
        assert contract in model_source
        assert contract not in backend_source
    assert "class RenderBackend" in backend_source
    assert '#include "../model/render_scene.h"' in backend_source
    assert '#include "../model/text_line.h"' in config_source
    assert '#include "../model/text_style.h"' in signal_source
    assert "backends/" not in config_source
    for forbidden_dependency in (
        "commands/",
        "diagnostics/",
        "protocol/",
        "runtime/",
        "backends/",
    ):
        assert forbidden_dependency not in model_source
    assert Path("native/subtitle_renderer/src/model/render_scene.h").is_file()


def test_track_ir_requires_resolved_plan_when_serializing_style():
    from krok_helper.subtitle_render.native.protocol import track_to_ir

    with pytest.raises(ValueError, match="resolved layout_plan"):
        track_to_ir(TimingTrack(), Style())


_NATIVE_PARITY_DIVERGED = pytest.mark.skipif(
    os.environ.get("KROK_SUBTITLE_NATIVE_PARITY_STRICT") != "1",
    reason=(
        "已知漂移：native CPU 渲染语义落后于 2026-07 的 Python painter 布局改动"
        "（N3 字体像素等），parity 恢复并入 GPU 计划（docs/字幕渲染-GPU后端逆向与实施计划.md §2.3）；"
        "设 KROK_SUBTITLE_NATIVE_PARITY_STRICT=1 可强制运行"
    ),
)


def _scoped_ir_track() -> TimingTrack:
    return TimingTrack(
        meta=TimingTrackMeta(title="曲名"),
        lines=[TimingLine(chars=[TimingChar("終", 3_000)], end_ms=4_000)],
    )


def _count_plan_rebuilds(monkeypatch):
    """数**真实整轨重建**次数（``assemble_track_layout_plan`` 调用）。

    不能用 ``store_track_layout_plan`` 计数：paint-only 编辑后缓存命中、逐行
    样式需要重绑时，重绑结果也会写回缓存（避免逐帧 rebind 击穿行级缓存），
    但那不是全量装配。拦截装配函数才能区分「重建」与「重绑写回」。

    返回重建过的轨道 id 列表（按重建顺序，含重复）。
    """
    import krok_helper.subtitle_render.engine.layout.plan.orchestrator as orchestrator

    rebuilds: list[int] = []
    real_assemble = orchestrator.assemble_track_layout_plan

    def counting_assemble(track, style, **kwargs):
        rebuilds.append(id(track))
        return real_assemble(track, style, **kwargs)

    monkeypatch.setattr(
        orchestrator, "assemble_track_layout_plan", counting_assemble
    )
    return rebuilds


def _write_fake_sidecar(tmp_path: Path, *, mode: str = "normal") -> Path:
    script = tmp_path / "fake_sidecar.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import json
            import sys
            import time

            mode = {mode!r}

            if mode == "slow_stages":
                time.sleep(0.2)
            sys.stdout.write("qt debug noise before ready\\n")
            sys.stdout.flush()
            for i in range(160):
                sys.stderr.write("qt warning %03d %s\\n" % (i, "x" * 1024))
            sys.stderr.flush()
            print(json.dumps({{"ok": True, "event": "ready", "schema": 1}}), flush=True)

            for raw in sys.stdin:
                request = json.loads(raw)
                command = request.get("cmd")
                if mode == "hang_after_ready":
                    time.sleep(30)
                if mode == "slow_stages" and command in {{"configure", "gpu_configure"}}:
                    time.sleep(0.2)
                if command == "configure":
                    print(json.dumps({{"ok": True, "event": "configured"}}), flush=True)
                elif command == "gpu_configure":
                    print(json.dumps({{"ok": True, "event": "gpu_configured"}}), flush=True)
                elif command == "gpu_resize_target":
                    print(json.dumps({{
                        "ok": True,
                        "event": "gpu_configured",
                        "width": request.get("width"),
                        "height": request.get("height"),
                        "dpr": request.get("dpr"),
                        "target_cache_hit": True,
                    }}), flush=True)
                elif command == "render_frame":
                    print(json.dumps({{"ok": True, "event": "frame_ready", "checksum": "fake", "render_ms": 1.25}}), flush=True)
                elif command == "render_frame_stats":
                    print(json.dumps({{"ok": True, "event": "frame_stats", "checksum": "fake", "render_ms": 1.25}}), flush=True)
                elif command == "render_range_stats":
                    frames = [
                        {{"t_ms": t_ms, "render_ms": 1.5, "checksum": "fake", "visible_lines": 1}}
                        for t_ms in request.get("t_ms", [])
                    ]
                    print(json.dumps({{"ok": True, "event": "range_stats", "frames": len(frames), "threads": request.get("threads", 1), "elapsed_ms": 3.0, "frame_stats": frames}}), flush=True)
                elif command == "render_range":
                    generation = request.get("generation", 0)
                    frames = request.get("t_ms", [])
                    shm_key = request.get("shm_key", "fake-shm")
                    ring_slots = request.get("ring_slots", 3)
                    print(json.dumps({{"ok": True, "event": "range_started", "generation": generation, "frames": len(frames), "threads": request.get("threads", 1), "shm_key": shm_key, "ring_slots": ring_slots, "width": 640, "height": 360}}), flush=True)
                    for index, t_ms in enumerate(frames):
                        print(json.dumps({{"ok": True, "event": "frame_ready", "generation": generation, "frame_index": index, "t_ms": t_ms, "render_ms": 1.5, "checksum": "fake", "payload": "shared_memory", "shm_key": shm_key, "slot_index": index % ring_slots, "slot_count": ring_slots, "slot_offset": 0, "slot_bytes": 64, "header_bytes": 64, "payload_offset": 64, "payload_bytes": 0, "width": 640, "height": 360, "stride": 2560, "pixel_format": "rgba8888"}}), flush=True)
                    print(json.dumps({{"ok": True, "event": "range_done", "generation": generation, "frames": len(frames), "frames_done": len(frames), "frames_emitted": len(frames), "cancelled": False}}), flush=True)
                elif command == "cancel_generation":
                    print(json.dumps({{"ok": True, "event": "generation_cancelled", "generation": request.get("generation", 0)}}), flush=True)
                elif command == "shutdown":
                    print(json.dumps({{"ok": True, "event": "shutdown"}}), flush=True)
                    if mode == "slow_shutdown":
                        time.sleep(0.6)
                    break
                else:
                    print(json.dumps({{"ok": False, "event": "error", "error": "bad command"}}), flush=True)
            """
        ),
        encoding="utf-8",
    )

    if os.name == "nt":
        launcher = tmp_path / "fake_sidecar.cmd"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return launcher

    launcher = tmp_path / "fake_sidecar"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    return launcher


def test_collect_referenced_font_families_from_dict_ir() -> None:
    """收集器：按 ``*font_family`` 字段后缀收集 IR/源对象里的族名。"""
    from krok_helper.subtitle_render.native.protocol import (
        collect_referenced_font_families,
    )

    ir = {
        "style": {
            "font_family": "Yu Gothic",
            "font_family_latin": "Segoe UI",
            "ruby_font_family_latin": "Arial",
            "ruby_font_family": None,
            "font_weight": 700,
        },
        "lines": [
            {"font_family": "MS Gothic", "font_weight": 400},
            {"font_family": "Yu Gothic", "font_weight": 500},
        ],
        "unrelated": {"font": "不是槽位名"},
    }

    families = collect_referenced_font_families(ir)

    assert families == ["Yu Gothic", "Segoe UI", "Arial", "MS Gothic"]


def test_collect_referenced_font_families_walks_objects_and_cycles() -> None:
    """dataclass / 普通对象 / 嵌套容器 / 环引用都能走，Qt 对象跳过。"""
    from dataclasses import dataclass

    from krok_helper.subtitle_render.native.protocol import (
        collect_referenced_font_families,
    )

    @dataclass
    class Scheme:
        font_family: str
        font_family_latin: str | None = None

    class Holder:
        def __init__(self) -> None:
            self.ruby_font_family = "MS Mincho"
            self._private_font_family = "私有字段不该收"

    cyclic: dict = {"schemes": []}
    cyclic["schemes"].append({"font_family": "楷体", "back": cyclic})

    families = collect_referenced_font_families(
        Scheme("Meiryo", "Arial"),
        Holder(),
        [cyclic, ("游ゴシック", 42), {"font_family": "游ゴシック"}],
    )

    # 裸字符串（无字段名）不收集；同名字段去重；环引用不无限递归。
    assert set(families) == {"Meiryo", "Arial", "MS Mincho", "楷体", "游ゴシック"}
    assert len(families) == 5

    from PyQt6.QtCore import QObject

    qt_node = {"self": None, "font_family": "QObject"}
    qt_node["self"] = QObject()

    assert collect_referenced_font_families(qt_node) == ["QObject"]


def test_font_face_slot_overrides_empty_family_never_queries_capabilities(monkeypatch):
    """空字体族不得触发能力查询（渲染线程上会走默认字体引擎 → 死锁环）。

    2026-10 打开工程「未响应」：IR 里未设置的槽位经 ``str(family or "")``
    变空串，``QRawFont.fromFont(QFont(""))`` 创建 MS Sans Serif 默认引擎，
    持 Qt 字体锁发 DirectWrite 告警→消息处理器抢 GIL，GUI 线程等锁即死。
    """
    from krok_helper.subtitle_render.engine.text import font_weight
    from krok_helper.subtitle_render.native.protocol import (
        _font_face_slot_overrides,
    )

    def _must_not_resolve(*args, **kwargs):
        raise AssertionError("empty family must not reach resolve_weight_plan")

    monkeypatch.setattr(font_weight, "resolve_weight_plan", _must_not_resolve)

    payload = {
        "font_family": "",
        "font_family_latin": None,
        "ruby_font_family": "",
        "font_weight": 400,
    }
    _font_face_slot_overrides(payload)

    assert payload["font_axis"] is False
    assert payload["latin_font_axis"] is False
    assert payload["ruby_font_axis"] is False
    assert payload["ruby_latin_font_axis"] is False


def test_font_face_slot_overrides_resolve_per_slot_italic(monkeypatch):
    """逐槽斜体按描边 2 跟随链解析后各自送入字体实例决策。

    italic=True 的工程里英数槽显式关斜体：latin 槽必须以 italic=False 求
    解，而不是跟着 payload 的主文字 italic 走（GPU 端 C++ 侧同链解析，
    Python 决策与之逐槽一致才能保证双后端同一 face）。
    """
    from krok_helper.subtitle_render.engine.text import font_weight
    from krok_helper.subtitle_render.native.protocol import (
        _font_face_slot_overrides,
    )

    seen = []

    class _Instance:
        def __init__(self, italic):
            self.synthetic_bold = False
            self.synthetic_italic = italic
            self.italic_axis_tag = None
            self.italic_axis_value = 0.0
            self.axis_value = 0.0
            self.axis_values = ()
            self.is_variable = False
            self.reason = None
            self.face_style = "Regular" if not italic else "Italic"
            self.face_weight = 400
            self.resource_path = ""

    def _fake_resolve(name, weight, italic=False):
        seen.append((str(name), int(weight), bool(italic)))
        return _Instance(italic)

    monkeypatch.setattr(font_weight, "resolve_font_instance", _fake_resolve)

    payload = {
        "font_family": "F Main",
        "font_family_latin": "F Latin",
        "ruby_font_family": "F Ruby",
        "ruby_font_family_latin": "F RubyLatin",
        "font_weight": 400,
        "italic": True,
        "latin_italic": False,
        "ruby_italic": None,
        "ruby_latin_italic": None,
    }
    _font_face_slot_overrides(payload)

    # (族, 字重, 斜体)：主文字 True；英数显式 False；注音日文跟随 True；
    # 注音英数跟随注音日文的生效值 True。
    assert seen == [
        ("F Main", 400, True),
        ("F Latin", 400, False),
        ("F Ruby", 400, True),
        ("F RubyLatin", 400, True),
    ]


@pytest.mark.parametrize("prefix", ["", "latin_", "ruby_", "ruby_latin_"])
def test_font_slot_reset_removes_previous_gpu_resource(prefix):
    from krok_helper.subtitle_render.native.protocol import apply_resolved_font_faces
    payload = {
        "font_family": "", "font_weight": 400,
        prefix + "font_resolved": {"resource_path": "previous.otf", "axes": {"wght": 900}},
        prefix + "font_axis": True,
    }
    apply_resolved_font_faces(payload)
    assert prefix + "font_resolved" not in payload
    assert payload[prefix + "font_axis"] is False


def test_font_preparation_resolves_other_slots_before_reporting_failure(monkeypatch):
    from krok_helper.subtitle_render.native.protocol import _font_face_slot_overrides
    from krok_helper.subtitle_render.engine.text import font_weight
    calls = []

    def resolve(family, weight, italic=False):
        calls.append(family)
        raise ValueError("unavailable: " + family)

    monkeypatch.setattr(font_weight, "resolve_font_instance", resolve)
    payload = {"font_family": "Main", "font_weight": 400,
        "font_family_latin": "Latin", "ruby_font_family": "Ruby",
        "ruby_font_family_latin": "Ruby Latin"}
    with pytest.raises(ValueError, match="unavailable: Main"):
        _font_face_slot_overrides(payload)
    assert calls == ["Main", "Latin", "Ruby", "Ruby Latin"]


