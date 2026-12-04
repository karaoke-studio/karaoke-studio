"""Process wrapper for the native subtitle renderer sidecar.

The C1 sidecar is deliberately optional.  Callers can probe availability and
fall back to the Python QPainter renderer when the executable has not been
built or when the process fails.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.engine.render.render_ir import build_render_ir
from krok_helper.subtitle_render.engine.export.progress_watchdog import (
    sidecar_send_stall_grace_s,
)
from krok_helper.subtitle_render.native.protocol import apply_resolved_font_faces
from .backend_selection import skia_requested
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.domain.models import Style
from .sidecar import (  # noqa: F401 - re-exported for existing callers
    NativeQueueFullError,
    NativeRendererError,
    NativeRendererExitError,
    NativeRendererLaunchError,
    NativeRendererStallError,
    NativeRendererTimeoutError,
    SharedFrameRingReader,
    SharedFrameSlot,
    SidecarProcess,
    StaleSharedFrameSlotError,
    _ABANDONED_SHARED_MEMORY,
    _ABANDONED_SHARED_MEMORY_LOCK,
    _ASYNC_EVENT_NAMES,
    _DEFAULT_HEARTBEAT_LEASE_S,
    _DEFAULT_SHM_DETACH_TIMEOUT_S,
    _LAUNCH_RETRY_DELAYS_S,
    _SHARED_FRAME_HEADER,
    _SHARED_FRAME_PIXEL_FORMATS,
    _SHARED_FRAME_READY,
    _TRANSIENT_LAUNCH_WINERRORS,
    _describe_executable_for_log,
    _event_int,
    _format_launch_os_error,
    _is_transient_launch_os_error,
    _sidecar_environment,
    _sidecar_plugin_roots,
    _sidecar_qt_bin_dir,
    _sidecar_subprocess_kwargs,
    _validated_readback_bands,
    abandoned_shared_memory_count,
    heartbeat_lease_s,
    repository_root,
    shared_memory_detach_timeout_s,
    sidecar_diagnostic,
)

_EXE_NAME = "krok_subtitle_renderer.exe" if os.name == "nt" else "krok_subtitle_renderer"

_log = logging.getLogger(__name__)


def default_native_renderer_path(root: Path | None = None) -> Path:
    """Return the default build-tree sidecar path used by local C1 smoke tests."""
    base = root or repository_root()
    return base / "build" / "native-renderer" / _EXE_NAME


def bundled_native_renderer_path(root: Path | None = None) -> Path:
    """Return the expected PyInstaller-bundled sidecar path."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / _EXE_NAME
    return default_native_renderer_path(root)


def resolve_native_renderer_path(
    executable_path: str | os.PathLike[str] | None = None,
    *,
    root: Path | None = None,
) -> Path | None:
    """Resolve the sidecar executable: explicit arg > env > bundled > build tree.

    发现顺序恢复为实验期语义（2026-07-19）：路径发现本身不激活任何 native 路径，
    激活仍由 ``native_preview_enabled()`` / export 侧各自的显式开关把关，默认关闭。
    """
    candidates: list[Path] = []
    if executable_path is not None:
        candidates.append(Path(executable_path))
    env_path = os.environ.get("KROK_SUBTITLE_NATIVE_RENDERER")
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(bundled_native_renderer_path(root))
    candidates.append(default_native_renderer_path(root))

    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.expanduser()
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file():
            return resolved
    return None


class NativeRendererProcess(SidecarProcess):
    """JSON-lines client for the legacy Direct2D ``krok_subtitle_renderer``."""

    def __init__(self, executable_path: str | os.PathLike[str] | None = None, **kwargs: Any) -> None:
        super().__init__(executable_path, **kwargs)
        # 导唱符轮廓表哈希门的进程内记忆（None = 从未发过表，首次必发）。
        # 生命周期与本 sidecar 进程一致：重启即新实例、记忆清零。
        self._last_vector_glyphs_hash: str | None = None

    def _resolve_executable(
        self,
        executable_path: str | os.PathLike[str] | None,
    ) -> Path | None:
        return resolve_native_renderer_path(executable_path)

    def configure(
        self,
        track: TimingTrack,
        style: Style,
        *,
        width: int,
        height: int,
        fps: int,
        dpr: float = 1.0,
        extra_tracks: list[TimingTrack] | None = None,
        duration_ms: int | None = None,
        relayout_scope: str | None = None,
        roll_shift_ms: int = 0,
        progress: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        ir_kwargs: dict[str, Any] = {
            "width": width,
            "height": height,
            "fps": fps,
            "dpr": dpr,
            "extra_tracks": extra_tracks,
        }
        if duration_ms is not None:
            ir_kwargs["duration_ms"] = duration_ms
        if relayout_scope is not None:
            # None = 全量重排（默认，行为同历史版本）；"titles" / "paint"
            # 分别表示仅标题或仅上色变化，歌词布局计划按签名复用。
            ir_kwargs["relayout_scope"] = relayout_scope
        if roll_shift_ms:
            ir_kwargs["roll_shift_ms"] = int(roll_shift_ms)
        from krok_helper.subtitle_render.engine.text.font_preparation import prepare_fonts
        prepare_fonts(track, style, extra_tracks)
        ir = build_render_ir(track, style, **ir_kwargs)
        # 统一字重解析的生效结果（face 字重 + 模拟标志）随 IR 下发，
        # GPU 端按显式决策建 face，不再独立匹配（见 protocol.py 注释）。
        from krok_helper.subtitle_render.engine.text.font_resource import FontResourceError
        try:
            apply_resolved_font_faces(ir)
        except FontResourceError as exc:
            raise NativeRendererError(str(exc)) from exc
        if progress is not None:
            # IR（Python 侧整轨重排）完成、即将进入 sidecar 场景构建等待。
            progress()
        # 导唱符轮廓表哈希门：轨道内容不变时表逐字节相同（表键即内容摘要），
        # 重发这 ~200KB（表化+精度收紧后）纯属浪费——sidecar 保留上一份表，
        # 哈希相符就不带表。任何失配（sidecar 重建 / 首次）自动回落整表重发。
        glyph_table = ir.get("vector_glyphs")
        if glyph_table is not None:
            import hashlib as _hashlib

            table_hash = _hashlib.sha256(
                json.dumps(glyph_table, sort_keys=True,
                           separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            ir["vector_glyphs_hash"] = table_hash
            if table_hash == self._last_vector_glyphs_hash:
                del ir["vector_glyphs"]
            else:
                self._last_vector_glyphs_hash = table_hash
        self._send({"cmd": "configure", "ir": ir})
        return self._expect_ok(
            self._read_until_event(
                "configured",
                timeout_s=self.configure_timeout_s,
                heartbeat_lease_s=heartbeat_lease_s(),
            )
        )

    def backend_info(self, *, force_warp: bool = False) -> dict[str, Any]:
        """Return Direct2D/D3D11 adapter capabilities without touching product UI."""
        self._send({"cmd": "backend_info", "force_warp": bool(force_warp)})
        return self._expect_ok(self._read_until_event("backend_info"))

    def configure_gpu(
        self,
        track: TimingTrack,
        style: Style,
        *,
        width: int,
        height: int,
        fps: int,
        dpr: float = 1.0,
        force_warp: bool = False,
        extra_tracks: list[TimingTrack] | None = None,
        duration_ms: int | None = None,
        prewarm_t_ms: int = 0,
        worker_count: int = 1,
        realization_enabled: bool = True,
        shared_resources: bool = False,
        wait_realizations: bool = False,
        defer_followers: bool = False,
        defer_realizations_until_first_frame: bool = False,
        realization_capacity: int | None = None,
        export_crop_top: int = 0,
        export_crop_height: int = 0,
        export_bands: list[tuple[int, int]] | None = None,
        relayout_scope: str | None = None,
        roll_shift_ms: int = 0,
        progress: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Configure the G1 DirectWrite scene without enabling the product path."""
        self.configure(
            track,
            style,
            width=width,
            height=height,
            fps=fps,
            dpr=dpr,
            extra_tracks=extra_tracks,
            duration_ms=duration_ms,
            relayout_scope=relayout_scope,
            roll_shift_ms=roll_shift_ms,
            progress=progress,
        )
        payload: dict[str, Any] = {
            "cmd": "gpu_configure",
            "force_warp": bool(force_warp),
            "prewarm_t_ms": max(int(prewarm_t_ms), 0),
            "worker_count": max(1, min(int(worker_count), 8)),
            "realization_enabled": bool(realization_enabled),
            "shared_resources": bool(shared_resources),
            "wait_realizations": bool(wait_realizations),
            "defer_followers": bool(defer_followers),
            "defer_realizations_until_first_frame": bool(
                defer_realizations_until_first_frame
            ),
            "export_crop_top": max(int(export_crop_top), 0),
            "export_crop_height": max(int(export_crop_height), 0),
            "export_bands": [
                {"top": max(int(top), 0), "height": max(int(band_height), 1)}
                for top, band_height in (export_bands or [])
            ],
        }
        if realization_capacity is not None:
            payload["realization_capacity"] = max(int(realization_capacity), 8192)
        self._send(payload)
        return self._expect_ok(
            self._read_until_event(
                "gpu_configured",
                timeout_s=self.gpu_configure_timeout_s,
                heartbeat_lease_s=heartbeat_lease_s(),
            )
        )

    def configure_style_gpu(
        self,
        style_ir: dict[str, Any],
        *,
        force_warp: bool = False,
        prewarm_t_ms: int = 0,
        worker_count: int = 1,
        defer_followers: bool = False,
        defer_realizations_until_first_frame: bool = False,
    ) -> dict[str, Any]:
        """Style-only differential configure (``gpu_configure_style``).

        ``style_ir`` 是 :func:`build_style_patch_ir` 的产物：sidecar 在上一
        次全量 configure 解析出的行数据上重放 style/titles/fx_sprites 段并
        逐行合并样式派生字段（动画/信号旗标/粒子 bursts）。尚未全量
        configure、画面段漂移或行集对不上时返回协议错误——调用方应回落
        全量 :meth:`configure_gpu`。
        """
        # Differential updates must resolve the same physical faces as a full
        # configure, including title and per-line style overrides.
        from krok_helper.subtitle_render.engine.text.font_resource import FontResourceError
        try:
            apply_resolved_font_faces(style_ir)
        except FontResourceError as exc:
            raise NativeRendererError(str(exc)) from exc
        payload: dict[str, Any] = {
            # Forward the complete generated snapshot. A second hand-maintained
            # section whitelist silently dropped line_layout_table in P6.
            **style_ir,
            "cmd": "gpu_configure_style",
            "force_warp": bool(force_warp),
            "prewarm_t_ms": max(int(prewarm_t_ms), 0),
            "worker_count": max(1, min(int(worker_count), 8)),
            "defer_followers": bool(defer_followers),
            "defer_realizations_until_first_frame": bool(
                defer_realizations_until_first_frame
            ),
        }
        self._send(payload)
        return self._expect_ok(
            self._read_until_event(
                "gpu_configured",
                timeout_s=self.gpu_configure_timeout_s,
                heartbeat_lease_s=heartbeat_lease_s(),
            )
        )

    def resize_gpu_target(
        self,
        *,
        width: int,
        height: int,
        dpr: float,
        force_warp: bool = False,
        prewarm_t_ms: int = 0,
        worker_count: int = 1,
        realization_enabled: bool = True,
    ) -> dict[str, Any]:
        """Reconfigure only preview target fields on the existing render IR."""
        self._send({
            "cmd": "gpu_resize_target",
            "width": max(int(width), 1),
            "height": max(int(height), 1),
            "dpr": max(float(dpr or 1.0), 0.01),
            "force_warp": bool(force_warp),
            "prewarm_t_ms": max(int(prewarm_t_ms), 0),
            "worker_count": max(1, min(int(worker_count), 8)),
            "realization_enabled": bool(realization_enabled),
            "wait_realizations": False,
            "defer_followers": True,
            "defer_realizations_until_first_frame": True,
        })
        return self._expect_ok(
            self._read_until_event(
                "gpu_configured",
                timeout_s=self.gpu_resize_timeout_s,
                heartbeat_lease_s=heartbeat_lease_s(),
            )
        )

    def begin_render_gpu_frame(
        self,
        t_ms: int,
        *,
        force_warp: bool = False,
        generation: int = 0,
        frame_index: int = 0,
        shm_key: str | None = None,
        include_checksum: bool = True,
        readback_bands: bool = False,
        packed_rgba: bool = False,
        packed_height: int = 0,
        slot_count: int = 1,
        request_serial: int | None = None,
    ) -> None:
        """Send a gpu_render_frame request without waiting for its response.

        With ``slot_count`` > 1 the sidecar writes ``frame_index % slot_count``
        into a multi-slot ring, so the caller may keep consuming the previous
        frame's slot while this one renders (G7 export pipelining). Collect the
        response with :meth:`finish_render_gpu_frame`.
        """
        payload: dict[str, Any] = {
            "cmd": "gpu_render_frame",
            "t_ms": int(t_ms),
            "force_warp": bool(force_warp),
            "generation": int(generation),
            "frame_index": int(frame_index),
            "include_checksum": bool(include_checksum),
            "readback_bands": bool(readback_bands),
            "packed_rgba": bool(packed_rgba),
            "slot_count": max(1, int(slot_count)),
        }
        if packed_height > 0:
            payload["packed_height"] = int(packed_height)
        if request_serial is not None:
            payload["request_serial"] = int(request_serial)
        if shm_key:
            payload["shm_key"] = str(shm_key)
        self._send(payload)

    def finish_render_gpu_frame(self) -> dict[str, Any]:
        """Collect the response for a pending begin_render_gpu_frame call."""
        while True:
            response = self._read_response()
            if not response.get("ok", False):
                if response.get("event") == "gpu_queue_full":
                    raise NativeQueueFullError(response)
                return self._expect_ok(response)
            if response.get("event") in {
                "gpu_frame_ready",
                "gpu_frame_dropped",
                "gpu_queue_full",
            }:
                return self._expect_ok(response)
            self._event_backlog.append(response)

    def try_finish_render_gpu_frame(
        self, timeout_s: float
    ) -> Optional[dict[str, Any]]:
        """Non-blocking variant of :meth:`finish_render_gpu_frame`.

        Returns ``None`` only when no response arrived within ``timeout_s``.
        Protocol errors and :class:`NativeQueueFullError` still raise — the
        continuous fill scheduler keeps workers saturated and must distinguish
        "nothing finished yet" from real failures.
        """
        while True:
            response = self._read_response_or_none(timeout_s=timeout_s)
            if response is None:
                return None
            if not response.get("ok", False):
                if response.get("event") == "gpu_queue_full":
                    raise NativeQueueFullError(response)
                return self._expect_ok(response)
            if response.get("event") in {
                "gpu_frame_ready",
                "gpu_frame_dropped",
                "gpu_queue_full",
            }:
                return self._expect_ok(response)
            self._event_backlog.append(response)

    def render_gpu_frame(
        self,
        t_ms: int,
        *,
        force_warp: bool = False,
        generation: int = 0,
        frame_index: int = 0,
        shm_key: str | None = None,
        include_checksum: bool = True,
        readback_bands: bool = False,
        packed_rgba: bool = False,
        packed_height: int = 0,
        slot_count: int = 1,
        request_serial: int | None = None,
    ) -> dict[str, Any]:
        """Render one configured G1 frame into a shared-memory RGBA slot."""
        self.begin_render_gpu_frame(
            t_ms,
            force_warp=force_warp,
            generation=generation,
            frame_index=frame_index,
            shm_key=shm_key,
            include_checksum=include_checksum,
            readback_bands=readback_bands,
            packed_rgba=packed_rgba,
            packed_height=packed_height,
            slot_count=slot_count,
            request_serial=request_serial,
        )
        return self.finish_render_gpu_frame()

    def present_gpu_frame(
        self,
        t_ms: int,
        *,
        parent_hwnd: int,
        x: int,
        y: int,
        width: int,
        height: int,
        src_x: int = 0,
        src_y: int = 0,
        force_warp: bool = False,
        generation: int = 0,
        frame_index: int = 0,
    ) -> dict[str, Any]:
        """Present one GPU frame in a DirectComposition child HWND without readback.

        ``x/y/width/height`` 为子窗口在父窗口客户区的物理矩形；``src_x/src_y``
        为该矩形在渲染纹理里的物理像素起点（场景矩形被视口裁剪时非零）。
        """
        request = {
            "cmd": "gpu_present_frame",
            "t_ms": int(t_ms),
            "force_warp": bool(force_warp),
            "generation": int(generation),
            "frame_index": int(frame_index),
            "parent_hwnd": str(int(parent_hwnd)),
            "x": int(x),
            "y": int(y),
            "width": int(width),
            "height": int(height),
            "src_x": int(src_x),
            "src_y": int(src_y),
        }
        self._send(request)
        return self._read_command_response(
            {"gpu_frame_presented", "gpu_frame_dropped"},
            request=request,
            waiting_for="gpu_present_frame",
        )

    def render_gpu_frame_direct(
        self,
        t_ms: int,
        *,
        force_warp: bool = False,
        generation: int = 0,
        frame_index: int = 0,
    ) -> dict[str, Any]:
        """Render one GPU frame to the sidecar texture WITHOUT presenting.

        「渲染可提前，播放必须到点」（2026-10 用户拍板）的第一步：渲染
        结果留在 sidecar 纹理里，由宿主在到点后调 present_rendered_gpu_frame
        上屏，持有等待用**真实渲染耗时**校准。
        """
        request = {
            "cmd": "gpu_render_frame_direct",
            "t_ms": int(t_ms),
            "force_warp": bool(force_warp),
            "generation": int(generation),
            "frame_index": int(frame_index),
        }
        self._send(request)
        # 取消代际时 sidecar 回 gpu_frame_dropped(reason=generation_cancelled)：
        # 不算渲染成功，调用方据此停止本代际的调度。
        return self._read_command_response(
            {"gpu_frame_rendered_direct", "gpu_frame_dropped"},
            request=request,
            waiting_for="gpu_render_frame_direct",
        )

    def present_rendered_gpu_frame(
        self,
        *,
        parent_hwnd: int,
        x: int,
        y: int,
        width: int,
        height: int,
        src_x: int = 0,
        src_y: int = 0,
        t_ms: int = 0,
        force_warp: bool = False,
        generation: int = 0,
    ) -> dict[str, Any]:
        """Present the last direct-rendered texture in the DComp child window."""
        request = {
            "cmd": "gpu_present_rendered",
            "t_ms": int(t_ms),
            "force_warp": bool(force_warp),
            "generation": int(generation),
            "parent_hwnd": str(int(parent_hwnd)),
            "x": int(x),
            "y": int(y),
            "width": int(width),
            "height": int(height),
            "src_x": int(src_x),
            "src_y": int(src_y),
        }
        self._send(request)
        return self._read_command_response(
            {"gpu_frame_presented", "gpu_frame_dropped"},
            request=request,
            waiting_for="gpu_present_rendered",
        )

    def close_gpu_preview(self, *, force_warp: bool = False) -> dict[str, Any]:
        """Destroy the sidecar-owned native preview child window."""
        request = {"cmd": "gpu_preview_close", "force_warp": bool(force_warp)}
        self._send(request)
        return self._read_command_response(
            {"gpu_preview_closed"},
            request=request,
            waiting_for="gpu_preview_close",
        )

    def pump_native_preview(self, *, force_warp: bool = False) -> dict[str, Any]:
        """Pump the sidecar's window message queue (deliver forwarded mouse input).

        DComp 子窗口的鼠标转发消息在暂停/空闲（无 present）时积压在
        sidecar 线程队列里；worker 空闲心跳周期性调用本命令把它投递出去。
        """
        request = {"cmd": "pump_native_preview", "force_warp": bool(force_warp)}
        self._send(request)
        return self._read_command_response(
            {"native_preview_pumped"},
            request=request,
            waiting_for="pump_native_preview",
        )

    def gpu_diagnostics(self, *, force_warp: bool = False) -> dict[str, Any]:
        """Read cache and DXGI memory counters without entering the frame hot path."""
        self._send({"cmd": "gpu_diagnostics", "force_warp": bool(force_warp)})
        return self._expect_ok(self._read_until_event("gpu_diagnostics"))

    def render_probe(
        self,
        *,
        width: int = 256,
        height: int = 144,
        force_warp: bool = False,
        draw_glyph: bool = True,
        rgba: tuple[int, int, int, int] = (51, 102, 204, 128),
        generation: int = 0,
        frame_index: int = 0,
        shm_key: str | None = None,
    ) -> dict[str, Any]:
        """Render the G0 transparent Direct2D probe and expose its shared-memory slot."""
        red, green, blue, alpha = (max(0, min(int(value), 255)) for value in rgba)
        payload: dict[str, Any] = {
            "cmd": "render_probe",
            "width": int(width),
            "height": int(height),
            "force_warp": bool(force_warp),
            "draw_glyph": bool(draw_glyph),
            "red": red,
            "green": green,
            "blue": blue,
            "alpha": alpha,
            "generation": int(generation),
            "frame_index": int(frame_index),
        }
        if shm_key:
            payload["shm_key"] = str(shm_key)
        self._send(payload)
        return self._read_command_response(
            {"probe_ready"},
            request=payload,
            waiting_for="render_probe",
        )

    def render_frame_png(self, t_ms: int, output_path: str | os.PathLike[str]) -> dict[str, Any]:
        request = {
            "cmd": "render_frame",
            "t_ms": int(t_ms),
            "output_path": str(Path(output_path)),
        }
        self._send(request)
        return self._read_command_response(
            {"frame_ready"}, request=request, waiting_for="render_frame"
        )

    def render_frame_stats(self, t_ms: int) -> dict[str, Any]:
        request = {"cmd": "render_frame_stats", "t_ms": int(t_ms)}
        self._send(request)
        return self._read_command_response(
            {"frame_stats"}, request=request, waiting_for="frame_stats"
        )

    def render_range_stats(self, timestamps_ms: list[int], *, threads: int) -> dict[str, Any]:
        request = {
            "cmd": "render_range_stats",
            "t_ms": [int(t_ms) for t_ms in timestamps_ms],
            "threads": int(threads),
        }
        self._send(request)
        return self._read_command_response(
            {"range_stats"}, request=request, waiting_for="range_stats"
        )


class NativeRendererProcessOwner:
    """Own one lazily started sidecar process with idempotent teardown.

    Preview schedulers remain responsible for their request/thread policy; this
    object owns only the repeated create/start/restart/close state transition.
    ``process_factory`` keeps tests and alternate launchers injectable.
    """

    def __init__(
        self,
        process_factory=NativeRendererProcess,
        **process_kwargs: Any,
    ) -> None:
        self._process_factory = process_factory
        self._process_kwargs = dict(process_kwargs)
        self._process: NativeRendererProcess | None = None
        self._lock = threading.RLock()

    @property
    def process(self) -> NativeRendererProcess | None:
        with self._lock:
            return self._process

    def ensure(self) -> NativeRendererProcess:
        with self._lock:
            process = self._process
            if process is not None and bool(getattr(process, "is_running", True)):
                return process
            if process is not None:
                self._process = None
                process.close()
            process = self._process_factory(**self._process_kwargs)
            try:
                process.start()
            except BaseException:
                process.close()
                raise
            self._process = process
            return process

    def close(self) -> None:
        with self._lock:
            process = self._process
            self._process = None
            if process is not None:
                process.close()

    def restart(self) -> NativeRendererProcess:
        self.close()
        return self.ensure()
