"""Shared Skia executable/runtime launch boundary, without a rendering policy."""
from __future__ import annotations
import logging
import os
from pathlib import Path
import sys
from PyQt6.QtCore import QLibraryInfo
from krok_helper.messages import SourceMessage
from krok_helper.linux_environment import restore_linux_library_path
from krok_helper.process_arch import process_arch
from .backend_selection import skia_renderer_override
from .sidecar import NativeRendererError, SidecarProcess, repository_root

_log = logging.getLogger(__name__)

# Windows 杀软扫描、冷启动加载 Qt/Vulkan DLL 与显卡初始化可能超过 5s；
# 放宽启动/握手/配置超时（向旧 D2D 预览 10s/30s 对齐），单帧读响应仍由
# response_timeout_s（默认 5s）把关以保持卡死检测灵敏度。
SKIA_STARTUP_TIMEOUT_S = 15.0
SKIA_GPU_SELECT_TIMEOUT_S = 30.0
SKIA_CONFIGURE_TIMEOUT_S = 30.0
SKIA_METRICS_TIMEOUT_S = 15.0


def resolve_skia_renderer_path() -> Path:
    override = skia_renderer_override()
    suffix = ".exe" if sys.platform == "win32" else ""
    name = "krok_skia_subtitle_renderer" + suffix
    system = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"
    arch = process_arch()
    api = "metal" if sys.platform == "darwin" else "vulkan"
    root = Path.home() / ".cache/krok-helper/skia-deps/native"
    candidates = [override] if override is not None else [
        Path(sys.executable).parent / name,
        repository_root() / "build/skia-deps/native" / f"{system}-{arch}-{api}" / name,
        root / f"{system}-{arch}-{api}" / name,
        root / f"{system}-{arch}-raster" / name,
    ]
    for candidate in candidates:
        if candidate.is_file(): return candidate.resolve()
    _log.warning(
        "未找到 Skia sidecar 可执行文件: frozen=%s override=%r candidates=%s",
        getattr(sys, "frozen", False),
        override,
        [str(c) for c in candidates],
    )
    raise NativeRendererError(SourceMessage("未找到 Skia 字幕 sidecar，请先用 --qt-root 构建或设置 KROK_SUBTITLE_SKIA_RENDERER"))


def skia_qml_import_dir(binary: Path) -> Path:
    """QML import root holding Krok.SubtitleSkia for the sidecar at ``binary``.

    A signed macOS bundle cannot keep the module in Contents/MacOS, so packages
    place it under Contents/Frameworks/qml; elsewhere it sits beside the binary.
    """
    parent = binary.parent
    # Legacy Windows updaters replace _internal but skip new root directories.
    if sys.platform == "win32" and getattr(sys, "frozen", False) and parent == Path(sys.executable).parent:
        return parent / "_internal/krok_helper/qml"
    if parent.name == "MacOS" and parent.parent.name == "Contents":
        bundled = parent.parent / "Frameworks" / "qml"
        if bundled.is_dir():
            return bundled
    return parent / "qml"


# The sidecar and this client ship from one source tree. Only breaking changes
# (removed/renamed fields, changed meaning, frame/IPC/metrics layout) bump this
# single version on both sides. New enum values and optional fields do not: an
# outdated sidecar rejects an unknown value with error_code "skia_unknown_value".
SKIA_PROTOCOL = 49


class SkiaSidecarProcess(SidecarProcess):
    def __init__(self, executable_path=None, **kwargs):
        kwargs.setdefault("startup_timeout_s", SKIA_STARTUP_TIMEOUT_S)
        kwargs.setdefault("configure_timeout_s", SKIA_CONFIGURE_TIMEOUT_S)
        kwargs.setdefault("gpu_configure_timeout_s", SKIA_GPU_SELECT_TIMEOUT_S)
        super().__init__(executable_path or resolve_skia_renderer_path(), **kwargs)

    def start(self):
        if self.is_running:
            return {"ok": True, "event": "already_running"}
        ready = super().start()
        if ready.get("backend") != "skia" or ready.get("skia_protocol") != SKIA_PROTOCOL:
            _log.error(
                "Skia sidecar 协议握手不匹配: executable=%s pid=%s expected_protocol=%s ready=%r",
                self.executable_path,
                self.process_id,
                SKIA_PROTOCOL,
                ready,
            )
            self.abort(reason="Skia protocol handshake failed")
            raise NativeRendererError(SourceMessage("Skia sidecar 的协议版本与当前程序不一致，请重新构建"))
        return ready

    def _launch_environment(self):
        env = super()._launch_environment() or os.environ.copy()
        restore_linux_library_path(env)
        qt_lib = QLibraryInfo.path(QLibraryInfo.LibraryPath.LibrariesPath)
        key = "DYLD_FRAMEWORK_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
        if sys.platform != "win32":
            env[key] = qt_lib + (os.pathsep + env[key] if env.get(key) else "")
        return env
