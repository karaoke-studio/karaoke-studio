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

_EXE_NAME = "krok_subtitle_renderer.exe" if os.name == "nt" else "krok_subtitle_renderer"
_SHARED_FRAME_HEADER = struct.Struct("<10i")
_SHARED_FRAME_READY = 2
_SHARED_FRAME_PIXEL_FORMATS = {
    1: "rgba8888",
    2: "bgra8888_premultiplied",
    3: "bgra8888_premultiplied_bands",
}
# QSharedMemory::detach() 内部要拿 Qt 的系统信号量。sidecar 若在持锁写帧时被
# TerminateProcess 杀掉，Win32 信号量不像互斥量那样有 abandoned 语义，锁会永久
# 停在「已占用」，detach 于是无限期阻塞 —— 导出线程再也走不到 ffmpeg 的
# stdin.close()，整单导出在最后一帧后死锁。超时后宁可漏掉这块映射（进程退出时
# 由系统回收），也不能把导出卡死。
_DEFAULT_SHM_DETACH_TIMEOUT_S = 5.0
_ABANDONED_SHARED_MEMORY: list[Any] = []
_ABANDONED_SHARED_MEMORY_LOCK = threading.Lock()

_log = logging.getLogger(__name__)


def shared_memory_detach_timeout_s() -> float:
    """``KROK_SUBTITLE_SHM_DETACH_TIMEOUT_S`` 覆盖的 detach 等待上限（秒）。"""
    raw = os.environ.get("KROK_SUBTITLE_SHM_DETACH_TIMEOUT_S")
    if raw is None or not raw.strip():
        return _DEFAULT_SHM_DETACH_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_SHM_DETACH_TIMEOUT_S
    return value if value > 0 else _DEFAULT_SHM_DETACH_TIMEOUT_S


_DEFAULT_HEARTBEAT_LEASE_S = 10.0


# 可能在「没有对应请求」的情况下出现在响应流里的事件：即发即弃的取消确认
# （send_cancel_generation 只写不读）与池化渲染（G5 提交）的完成/流控回执。
# _read_command_response 遇到这些事件一律转存积压队列，绝不当作当前命令的响应。
_ASYNC_EVENT_NAMES = frozenset(
    {
        "generation_cancelled",
        "gpu_frame_ready",
        "gpu_frame_dropped",
        "gpu_queue_full",
    }
)


def heartbeat_lease_s() -> float:
    """看门狗租期（秒）：sidecar 心跳（progress 事件）一次能续多久的等待。

    ``KROK_SUBTITLE_HEARTBEAT_LEASE_S`` 覆盖。sidecar 的长任务（场景构建/
    realization 预热/逐帧导出）每 250ms 上报心跳；租期必须远大于该节流间隔
    （默认 10s = 连丢 40 拍才判死），只拦截真死锁，不误杀慢活。
    """
    raw = os.environ.get("KROK_SUBTITLE_HEARTBEAT_LEASE_S")
    if raw is None or not raw.strip():
        return _DEFAULT_HEARTBEAT_LEASE_S
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_HEARTBEAT_LEASE_S
    return value if value > 0 else _DEFAULT_HEARTBEAT_LEASE_S


def abandoned_shared_memory_count() -> int:
    """detach 尚未返回的共享内存块数（含刚被放弃的那些，诊断用）。"""
    with _ABANDONED_SHARED_MEMORY_LOCK:
        return len(_ABANDONED_SHARED_MEMORY)


def _sidecar_subprocess_kwargs(platform: str | None = None) -> dict[str, Any]:
    """Return platform-specific flags for launching the renderer sidecar."""
    if (platform or sys.platform) != "win32":
        return {}
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
    }


_LAUNCH_RETRY_DELAYS_S: tuple[float, ...] = (0.15, 0.45)
_TRANSIENT_LAUNCH_WINERRORS = frozenset({5, 32})


def _describe_executable_for_log(path: Path) -> str:
    """Return lightweight file state metadata for startup failure diagnostics."""
    try:
        exists = path.exists()
        is_file = path.is_file()
        size = path.stat().st_size if is_file else None
    except OSError as exc:
        return f"stat_error={type(exc).__name__}({exc})"
    return f"exists={exists} is_file={is_file} size={size}"


def _is_transient_launch_os_error(exc: OSError) -> bool:
    """Windows AV / Defender real-time scan locks often surface as WinError 5 or 32."""
    if os.name != "nt":
        return False
    return (
        isinstance(exc, PermissionError)
        or getattr(exc, "winerror", None) in _TRANSIENT_LAUNCH_WINERRORS
    )


def _format_launch_os_error(executable_path: Path, exc: OSError) -> str:
    winerror = getattr(exc, "winerror", None)
    if isinstance(exc, PermissionError) or winerror == 5:
        return SourceMessage(
            "无法启动字幕渲染进程（[WinError 5] 拒绝访问，可能被安全软件或 "
            "Windows Defender 拦截/锁定，请将软件安装目录加入白名单）："
            "{path}（{error}）", path=executable_path, error=exc,
        )
    if winerror == 32:
        return SourceMessage(
            "无法启动字幕渲染进程（[WinError 32] 文件正被其他程序占用，可能正在被安全软件扫描）："
            "{path}（{error}）", path=executable_path, error=exc,
        )
    return SourceMessage("无法启动字幕渲染进程：{path}（{error}）", path=executable_path, error=exc)


def sidecar_diagnostic(message: str) -> SourceMessage:
    """Decode the native protocol's five compound errors without parsing their details."""
    prefix, separator, detail = message.partition("：")
    if separator and prefix in {
        "Skia 共享帧创建失败", "Skia 共享帧容量分配失败", "Skia 图片导唱符几何无效",
        "Skia 度量参数无效", "Skia 最终几何无效",
    }:
        return SourceMessage(prefix + "：{detail}", detail=detail)
    return SourceMessage(message)


class NativeRendererError(RuntimeError):
    """Raised when the native sidecar reports an error or exits unexpectedly."""


class NativeRendererLaunchError(NativeRendererError):
    """Raised when spawning or bootstrapping the sidecar process fails."""


class NativeRendererTimeoutError(NativeRendererError):
    """Raised when waiting for a sidecar protocol response times out."""


class NativeRendererExitError(NativeRendererError):
    """Raised when the sidecar exits or closes stdout unexpectedly."""


class NativeRendererStallError(NativeRendererError):
    """Sidecar stopped making progress (frame wait / request write / heartbeat).

    与普通协议错误区分：这类失败通常是 GPU 进程楔死，重启 sidecar 并从
    已写帧继续有机会恢复；只有重启额度耗尽才应回退 CPU。
    """


class NativeQueueFullError(NativeRendererError):
    """Raised when the sidecar reports ``gpu_queue_full``.

    这是流控信号（in-flight 池满，常见于某 worker 短暂停顿时的提交堆积），
    不是渲染器故障：调用方应短暂退避后重发，而不是重启 sidecar。
    """

    def __init__(self, response: dict[str, Any]) -> None:
        super().__init__(sidecar_diagnostic(str(response.get("error") or response)))
        self.response = response


class StaleSharedFrameSlotError(NativeRendererError):
    """共享环槽位已被更新的帧复用，事件所指向的帧已不存在。

    槽位 = frame_index % slot_count：GUI 在途窗口超过槽位数时，事件(N)
    被消费前帧 N+slot_count 可能已覆写同槽。这是「丢一帧」的良性条件
    （后续帧的事件就在队列后面），调用方应跳过该事件继续，绝不能据此
    杀 sidecar 重启（2026-10 预热负载升高后实测触发，曾被当渲染器故
    障引发无谓重启循环）。
    """


@dataclass(frozen=True)
class SharedFrameSlot:
    """A copied RGBA frame read from one native shared-memory ring slot."""

    shm_key: str
    slot_index: int
    generation: int
    frame_index: int
    t_ms: int
    width: int
    height: int
    stride: int
    pixel_format: str
    payload: bytes

    def to_qimage(self):
        """Return a detached ``QImage`` backed by this slot payload copy."""
        if self.pixel_format not in {"rgba8888", "bgra8888_premultiplied"}:
            raise NativeRendererError(f"unsupported shared frame pixel format: {self.pixel_format}")
        from PyQt6.QtGui import QImage

        image_format = (
            QImage.Format.Format_RGBA8888
            if self.pixel_format == "rgba8888"
            else QImage.Format.Format_ARGB32_Premultiplied
        )
        image = QImage(
            self.payload,
            self.width,
            self.height,
            self.stride,
            image_format,
        )
        if image.isNull():
            raise NativeRendererError("failed to construct QImage from shared frame payload")
        return image.copy()


class SharedFrameRingReader:
    """Attach to the native renderer's ``QSharedMemory`` ring and copy ready slots."""

    def __init__(self, shm_key: str) -> None:
        if not shm_key:
            raise NativeRendererError("shared memory key is empty")
        self.shm_key = str(shm_key)
        self._shared = None

    @classmethod
    def from_event(cls, frame_ready_event: dict[str, Any]) -> "SharedFrameRingReader":
        return cls(str(frame_ready_event.get("shm_key") or ""))

    @property
    def is_attached(self) -> bool:
        return bool(self._shared is not None and self._shared.isAttached())

    def attach(self) -> None:
        if self.is_attached:
            return
        from PyQt6.QtCore import QSharedMemory

        if self.shm_key.startswith("posix:"):
            from PyQt6.QtCore import QNativeIpcKey
            native_key = QNativeIpcKey.fromString(self.shm_key)
            if native_key.isEmpty() or native_key.type() != QNativeIpcKey.Type.PosixRealtime:
                raise NativeRendererError(SourceMessage("无效的 POSIX 共享内存键"))
            shared = QSharedMemory(native_key)
        else:
            shared = QSharedMemory(self.shm_key)
        if not shared.attach(QSharedMemory.AccessMode.ReadOnly):
            raise NativeRendererError(
                f"failed to attach native shared memory {self.shm_key!r}: {shared.errorString()}"
            )
        self._shared = shared

    def close(self, *, timeout_s: float | None = None) -> None:
        """detach 共享内存；detach 卡住时超时放弃，绝不阻塞调用方。

        Qt 的 detach 要先拿跨进程系统信号量，sidecar 被强杀会把这把锁永久留在
        「已占用」（见 ``_DEFAULT_SHM_DETACH_TIMEOUT_S`` 处的说明）。detach 因此
        放到守护线程里做：超时就把 ``QSharedMemory`` 挂进模块级列表 —— 既让本次
        导出继续收尾（关 ffmpeg stdin、封装成片），又保证 Python 不会在垃圾回收
        时析构它、把 detach 的死等换个线程重演一遍。
        """
        shared = self._shared
        self._shared = None
        if shared is None:
            return
        timeout = (
            shared_memory_detach_timeout_s()
            if timeout_s is None
            else max(float(timeout_s), 0.0)
        )
        detached = threading.Event()

        def _detach() -> None:
            try:
                if shared.isAttached():
                    shared.detach()
            except RuntimeError:
                # During exceptional QApplication teardown Qt may delete the
                # QSharedMemory wrapper before the preview worker reaches its
                # finally block. Closing must remain idempotent in that order.
                pass
            finally:
                detached.set()
                with _ABANDONED_SHARED_MEMORY_LOCK:
                    if shared in _ABANDONED_SHARED_MEMORY:
                        _ABANDONED_SHARED_MEMORY.remove(shared)

        worker = threading.Thread(
            target=_detach, name="native-shm-detach", daemon=True
        )
        with _ABANDONED_SHARED_MEMORY_LOCK:
            _ABANDONED_SHARED_MEMORY.append(shared)
        worker.start()
        if detached.wait(timeout):
            return
        _log.warning(
            "共享内存 %s 的 detach 超过 %.1fs 未返回（sidecar 可能持锁退出），"
            "已放弃该映射以免阻塞导出收尾",
            self.shm_key,
            timeout,
        )

    def __enter__(self) -> "SharedFrameRingReader":
        self.attach()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def read_frame(self, frame_ready_event: dict[str, Any]) -> SharedFrameSlot:
        """Copy and validate the slot described by a ``frame_ready`` event."""
        self._validate_event_payload(frame_ready_event)
        self.attach()
        assert self._shared is not None

        slot_offset = _event_int(frame_ready_event, "slot_offset")
        header_bytes = _event_int(frame_ready_event, "header_bytes")
        payload_offset = _event_int(frame_ready_event, "payload_offset")
        payload_bytes = _event_int(frame_ready_event, "payload_bytes")
        slot_index = _event_int(frame_ready_event, "slot_index")
        slot_bytes = _event_int(frame_ready_event, "slot_bytes")
        if header_bytes < _SHARED_FRAME_HEADER.size:
            raise NativeRendererError(f"shared frame header is too small: {header_bytes}")
        if slot_offset < 0 or payload_offset < 0 or payload_bytes < 0 or slot_bytes <= 0:
            raise NativeRendererError("shared frame event contains invalid slot bounds")
        if payload_offset < slot_offset + header_bytes:
            raise NativeRendererError("shared frame payload overlaps slot header")

        shared_size = int(self._shared.size())
        required_size = payload_offset + payload_bytes
        header_end = slot_offset + header_bytes
        slot_end = slot_offset + slot_bytes
        if header_end > shared_size or slot_end > shared_size:
            raise NativeRendererError("shared frame slot exceeds shared memory size")
        if required_size > shared_size:
            raise NativeRendererError(
                f"shared frame payload exceeds shared memory size: {required_size} > {shared_size}"
            )

        if not self._shared.lock():
            raise NativeRendererError(
                f"failed to lock native shared memory {self.shm_key!r}: {self._shared.errorString()}"
            )
        try:
            pointer = self._shared.constData()
            pointer.setsize(shared_size)
            view = memoryview(pointer)
            header_snapshot = bytes(view[slot_offset : slot_offset + _SHARED_FRAME_HEADER.size])
            payload = bytes(view[payload_offset:required_size])
        finally:
            self._shared.unlock()

        header = _SHARED_FRAME_HEADER.unpack(header_snapshot)
        (
            state,
            generation,
            frame_index,
            t_ms,
            width,
            height,
            stride,
            format_id,
            header_payload_offset,
            header_payload_bytes,
        ) = header
        if state != _SHARED_FRAME_READY:
            raise NativeRendererError(f"shared frame slot is not ready: state={state}")
        pixel_format = _SHARED_FRAME_PIXEL_FORMATS.get(format_id)
        if pixel_format is None:
            raise NativeRendererError(f"unsupported shared frame pixel format id: {format_id}")
        if slot_offset + header_payload_offset != payload_offset:
            # 事件与槽内来自不同的写入门类/帧（槽被覆写）：过时槽的
            # 布局形态，与 frame_index/t_ms 错配同类，按丢帧处理。
            raise StaleSharedFrameSlotError(
                "shared frame payload offset does not match slot header"
            )
        if header_payload_bytes != payload_bytes:
            raise StaleSharedFrameSlotError(
                "shared frame payload byte count does not match slot header"
            )
        self._validate_header_matches_event(
            frame_ready_event,
            generation=generation,
            frame_index=frame_index,
            t_ms=t_ms,
            width=width,
            height=height,
            stride=stride,
            pixel_format=pixel_format,
        )

        if pixel_format == "bgra8888_premultiplied_bands":
            bands = _validated_readback_bands(
                frame_ready_event,
                width=width,
                height=height,
                stride=stride,
                payload_bytes=payload_bytes,
            )
            expanded = bytearray(stride * height)
            for top, band_height, packed_top in bands:
                source_start = packed_top * stride
                source_end = source_start + band_height * stride
                destination_start = top * stride
                expanded[
                    destination_start : destination_start + band_height * stride
                ] = payload[source_start:source_end]
            payload = bytes(expanded)
            pixel_format = "bgra8888_premultiplied"

        return SharedFrameSlot(
            shm_key=self.shm_key,
            slot_index=slot_index,
            generation=generation,
            frame_index=frame_index,
            t_ms=t_ms,
            width=width,
            height=height,
            stride=stride,
            pixel_format=pixel_format,
            payload=payload,
        )

    def read_qimage(self, frame_ready_event: dict[str, Any]):
        """Copy a ready RGBA slot directly into one detached ``QImage``.

        Unlike ``read_frame(...).to_qimage()``, this path performs one full-frame
        copy (shared memory -> QImage) instead of staging through a Python
        ``bytes`` object. It is the G2 preview consumption path.
        """
        from PyQt6.QtGui import QImage

        self._validate_event_payload(frame_ready_event)
        self.attach()
        assert self._shared is not None

        slot_offset = _event_int(frame_ready_event, "slot_offset")
        header_bytes = _event_int(frame_ready_event, "header_bytes")
        payload_offset = _event_int(frame_ready_event, "payload_offset")
        payload_bytes = _event_int(frame_ready_event, "payload_bytes")
        slot_bytes = _event_int(frame_ready_event, "slot_bytes")
        if header_bytes < _SHARED_FRAME_HEADER.size:
            raise NativeRendererError(f"shared frame header is too small: {header_bytes}")
        if slot_offset < 0 or payload_offset < 0 or payload_bytes < 0 or slot_bytes <= 0:
            raise NativeRendererError("shared frame event contains invalid slot bounds")
        if payload_offset < slot_offset + header_bytes:
            raise NativeRendererError("shared frame payload overlaps slot header")
        shared_size = int(self._shared.size())
        if slot_offset + slot_bytes > shared_size or payload_offset + payload_bytes > shared_size:
            raise NativeRendererError("shared frame slot exceeds shared memory size")

        if not self._shared.lock():
            raise NativeRendererError(
                f"failed to lock native shared memory {self.shm_key!r}: "
                f"{self._shared.errorString()}"
            )
        try:
            pointer = self._shared.constData()
            pointer.setsize(shared_size)
            source = memoryview(pointer)
            header = _SHARED_FRAME_HEADER.unpack_from(source, slot_offset)
            (
                state,
                generation,
                _frame_index,
                t_ms,
                width,
                height,
                stride,
                format_id,
                header_payload_offset,
                header_payload_bytes,
            ) = header
            if state != _SHARED_FRAME_READY:
                raise NativeRendererError(f"shared frame slot is not ready: state={state}")
            pixel_format = _SHARED_FRAME_PIXEL_FORMATS.get(format_id)
            if pixel_format not in {
                "rgba8888",
                "bgra8888_premultiplied",
                "bgra8888_premultiplied_bands",
            }:
                raise NativeRendererError(f"unsupported shared frame pixel format id: {format_id}")
            if slot_offset + header_payload_offset != payload_offset:
                raise StaleSharedFrameSlotError(
                    "shared frame payload offset does not match slot header"
                )
            if header_payload_bytes != payload_bytes:
                raise StaleSharedFrameSlotError(
                    "shared frame payload byte count does not match slot header"
                )
            self._validate_header_matches_event(
                frame_ready_event,
                generation=generation,
                frame_index=_frame_index,
                t_ms=t_ms,
                width=width,
                height=height,
                stride=stride,
                pixel_format=pixel_format,
            )
            banded = pixel_format == "bgra8888_premultiplied_bands"
            if width <= 0 or height <= 0 or stride < width * 4:
                raise NativeRendererError("shared frame contains invalid RGBA dimensions")
            bands = (
                _validated_readback_bands(
                    frame_ready_event,
                    width=width,
                    height=height,
                    stride=stride,
                    payload_bytes=payload_bytes,
                )
                if banded
                else [(0, height, 0)]
            )
            if not banded and payload_bytes < stride * height:
                raise NativeRendererError("shared frame contains truncated RGBA payload")

            image_format = (
                QImage.Format.Format_RGBA8888
                if pixel_format == "rgba8888"
                else QImage.Format.Format_ARGB32_Premultiplied
            )
            image = QImage(width, height, image_format)
            if image.isNull():
                raise NativeRendererError("failed to allocate QImage for shared frame")
            if banded:
                image.fill(0)
            destination_pointer = image.bits()
            destination_pointer.setsize(image.sizeInBytes())
            destination = memoryview(destination_pointer)
            destination_stride = image.bytesPerLine()
            # numpy 块拷贝：逐行 memoryview 切片赋值在 ~1500 行的预览帧上要
            # 10ms+（2026-10 预览帧率地板的主要成分之一），按条带整块拷贝
            # 降到 ~1ms 量级。
            row_bytes = width * 4
            destination_rows = np.frombuffer(
                destination, dtype=np.uint8
            ).reshape(height, destination_stride)
            source_bytes = np.frombuffer(source, dtype=np.uint8)
            for top, band_height, packed_top in bands:
                band_source = source_bytes[
                    payload_offset + packed_top * stride : payload_offset
                    + (packed_top + band_height) * stride
                ].reshape(band_height, stride)[:, :row_bytes]
                destination_rows[top : top + band_height, :row_bytes] = band_source
            if "realization_path_ready" in frame_ready_event:
                image.setText(
                    "gpu_realization_path",
                    "baked" if frame_ready_event["realization_path_ready"] else "raw",
                )
                image.setText("gpu_generation", str(generation))
            return image
        finally:
            self._shared.unlock()

    @contextmanager
    def borrow_packed_rgba_view(self, frame_ready_event: dict[str, Any]):
        """Borrow one tightly packed RGBA slot until the caller resumes.

        The export scheduler owns a slot until its synchronous ffmpeg write
        returns. Other workers may fill other slots while this view is
        borrowed, but this slot is not submitted again until the generator
        resumes.
        """
        self._validate_event_payload(frame_ready_event)
        self.attach()
        assert self._shared is not None

        slot_offset = _event_int(frame_ready_event, "slot_offset")
        payload_offset = _event_int(frame_ready_event, "payload_offset")
        payload_bytes = _event_int(frame_ready_event, "payload_bytes")
        slot_bytes = _event_int(frame_ready_event, "slot_bytes")
        shared_size = int(self._shared.size())
        if (
            slot_offset < 0
            or payload_offset < 0
            or payload_bytes < 0
            or slot_bytes <= 0
            or slot_offset + slot_bytes > shared_size
            or payload_offset + payload_bytes > shared_size
        ):
            raise NativeRendererError("shared frame slot exceeds shared memory size")
        if not self._shared.lock():
            raise NativeRendererError(
                f"failed to lock native shared memory {self.shm_key!r}: "
                f"{self._shared.errorString()}"
            )

        source = None
        payload = None
        try:
            pointer = self._shared.constData()
            pointer.setsize(shared_size)
            source = memoryview(pointer)
            header = _SHARED_FRAME_HEADER.unpack_from(source, slot_offset)
            (
                state,
                generation,
                frame_index,
                t_ms,
                width,
                height,
                stride,
                format_id,
                header_payload_offset,
                header_payload_bytes,
            ) = header
            pixel_format = _SHARED_FRAME_PIXEL_FORMATS.get(format_id)
            if state != _SHARED_FRAME_READY or pixel_format != "rgba8888":
                raise NativeRendererError(
                    "packed export slot is not ready straight RGBA data"
                )
            if slot_offset + header_payload_offset != payload_offset:
                raise NativeRendererError(
                    "shared frame payload offset does not match slot header"
                )
            if header_payload_bytes != payload_bytes:
                raise NativeRendererError(
                    "shared frame payload byte count does not match slot header"
                )
            self._validate_header_matches_event(
                frame_ready_event,
                generation=generation,
                frame_index=frame_index,
                t_ms=t_ms,
                width=width,
                height=height,
                stride=stride,
                pixel_format=pixel_format,
            )
            if stride != width * 4 or payload_bytes != stride * height:
                raise NativeRendererError(
                    "packed export slot is not tightly packed full-frame RGBA"
                )
            payload = source[payload_offset : payload_offset + payload_bytes]
        finally:
            self._shared.unlock()

        try:
            assert payload is not None
            yield payload
        finally:
            payload.release()
            assert source is not None
            source.release()

    def _validate_event_payload(self, frame_ready_event: dict[str, Any]) -> None:
        if frame_ready_event.get("event") not in {
            "frame_ready",
            "probe_ready",
            "gpu_frame_ready",
        }:
            # 带上实际事件名：``gpu_frame_dropped`` 是正常信号（调用方应重发），
            # 其它事件才是协议错误，排查时不必再复现一次才知道收到了什么。
            raise NativeRendererError(
                "shared frame reader expects a frame_ready, probe_ready, or "
                "gpu_frame_ready event"
                f" (got {frame_ready_event.get('event')!r})"
            )
        if frame_ready_event.get("payload") != "shared_memory":
            raise NativeRendererError("frame_ready event does not describe a shared memory payload")
        event_key = str(frame_ready_event.get("shm_key") or "")
        if event_key != self.shm_key:
            raise NativeRendererError(
                f"frame_ready shared memory key mismatch: {event_key!r} != {self.shm_key!r}"
            )

    def _validate_header_matches_event(
        self,
        frame_ready_event: dict[str, Any],
        *,
        generation: int,
        frame_index: int,
        t_ms: int,
        width: int,
        height: int,
        stride: int,
        pixel_format: str,
    ) -> None:
        expected = {
            "generation": generation,
            "frame_index": frame_index,
            "t_ms": t_ms,
            "width": width,
            "height": height,
            "stride": stride,
        }
        for key, actual in expected.items():
            if _event_int(frame_ready_event, key) != actual:
                if key in {"frame_index", "t_ms"}:
                    # 槽位被更新的帧覆写（事件过时）：丢帧级良性条件，
                    # 见 StaleSharedFrameSlotError。结构性字段（generation/
                    # 尺寸/步长）不匹配仍按硬错误处理。
                    raise StaleSharedFrameSlotError(
                        f"shared frame slot no longer matches event field {key}"
                    )
                raise NativeRendererError(f"shared frame slot no longer matches event field {key}")
        event_format = str(frame_ready_event.get("pixel_format") or "")
        if event_format and event_format != pixel_format:
            raise NativeRendererError(
                f"shared frame pixel format mismatch: {event_format!r} != {pixel_format!r}"
            )


def _event_int(event: dict[str, Any], key: str) -> int:
    value = event.get(key)
    if isinstance(value, bool) or value is None:
        raise NativeRendererError(f"shared frame event is missing integer field {key!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise NativeRendererError(f"shared frame event field {key!r} is not an integer") from exc


def _validated_readback_bands(
    event: dict[str, Any],
    *,
    width: int,
    height: int,
    stride: int,
    payload_bytes: int,
) -> list[tuple[int, int, int]]:
    raw_bands = event.get("bands")
    if not isinstance(raw_bands, list):
        raise NativeRendererError("banded shared frame is missing bands metadata")
    bands: list[tuple[int, int, int]] = []
    occupied_payload_end = 0
    previous_bottom = 0
    for raw in raw_bands:
        if not isinstance(raw, dict):
            raise NativeRendererError("banded shared frame contains invalid band metadata")
        try:
            top = int(raw["top"])
            band_height = int(raw["height"])
            packed_top = int(raw["packed_top"])
        except (KeyError, TypeError, ValueError) as exc:
            raise NativeRendererError(
                "banded shared frame contains invalid band coordinates"
            ) from exc
        if (
            top < 0
            or band_height <= 0
            or top + band_height > height
            or packed_top < 0
            or top < previous_bottom
        ):
            raise NativeRendererError("banded shared frame band is outside the target")
        packed_end = (packed_top + band_height) * stride
        if packed_top * stride < occupied_payload_end or packed_end > payload_bytes:
            raise NativeRendererError("banded shared frame band exceeds packed payload")
        bands.append((top, band_height, packed_top))
        previous_bottom = top + band_height
        occupied_payload_end = packed_end
    if occupied_payload_end != payload_bytes:
        raise NativeRendererError("banded shared frame payload size does not match bands")
    return bands


def repository_root() -> Path:
    return Path(__file__).resolve().parents[3]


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


def _sidecar_qt_bin_dir(executable_path: Path) -> Path | None:
    """Return the aqt-installed Qt bin dir the sidecar needs on PATH, if any.

    构建树里的 sidecar exe 旁没有 Qt DLL；它链接的是与 PyQt6 同版本、由
    ``run_native_renderer_smoke.ps1`` 安装到 %LOCALAPPDATA% 的 Qt。打包（frozen）
    形态下 DLL 应随包分发在 exe 旁，此时不注入，避免遮蔽打包 DLL。
    """
    if os.name != "nt":
        return None
    package_roots = [executable_path.parent]
    if getattr(sys, "frozen", False):
        package_roots.append(Path(sys.executable).resolve().parent / "_internal")
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            package_roots.append(Path(meipass))
    for root in package_roots:
        for candidate in (root, root / "PyQt6" / "Qt6" / "bin"):
            if (candidate / "Qt6Core.dll").is_file():
                return candidate
    try:
        from PyQt6.QtCore import qVersion
    except ImportError:
        return None
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    qt_bin = (
        Path(local_app_data)
        / "krok-helper"
        / "qt"
        / qVersion()
        / "msvc2022_64"
        / "bin"
    )
    if (qt_bin / "Qt6Core.dll").is_file():
        return qt_bin
    return None


def _sidecar_plugin_roots(qt_bin: Path) -> list[Path]:
    """Qt plugin dirs for the sidecar, in search order.

    第一个是 sidecar 实际链接的那套 Qt 的 plugins（平台插件必须从这里来）。
    构建树里那套 aqt Qt 只装了 ``--archives qtbase``，**没有 qtimageformats
    模块**，也就没有 ``imageformats/qwebp.dll``——行背景带的动图预设是
    animated WebP，缺了它就退化成静帧。这里把 PyQt6 自带的（同版本、同工具链
    的）插件目录追加到搜索路径，补上 qwebp；打包形态下两者本来就是同一个目录，
    追加会被去重。
    """
    roots: list[Path] = []
    for plugin_root in (qt_bin.parent / "plugins", qt_bin / "plugins"):
        if (plugin_root / "platforms" / "qwindows.dll").is_file():
            roots.append(plugin_root)
            break
    try:
        import PyQt6

        pyqt_plugins = Path(PyQt6.__file__).resolve().parent / "Qt6" / "plugins"
    except Exception:                                        # pragma: no cover
        pyqt_plugins = None
    if (
        pyqt_plugins is not None
        and (pyqt_plugins / "imageformats" / "qwebp.dll").is_file()
        and pyqt_plugins not in roots
    ):
        roots.append(pyqt_plugins)
    return roots


def _sidecar_environment(executable_path: Path) -> dict[str, str] | None:
    """Build the child environment for local and PyInstaller Qt layouts."""
    if os.name != "nt":
        return None
    env = dict(os.environ)
    changed = False
    qt_bin = _sidecar_qt_bin_dir(executable_path)
    if qt_bin is not None:
        env["PATH"] = str(qt_bin) + os.pathsep + env.get("PATH", "")
        changed = True
        plugin_roots = _sidecar_plugin_roots(qt_bin)
        if plugin_roots:
            env["QT_PLUGIN_PATH"] = os.pathsep.join(str(root) for root in plugin_roots)
    return env if changed else None


class NativeRendererProcess:
    """Small JSON-lines client for ``krok_subtitle_renderer``."""

    def __init__(
        self,
        executable_path: str | os.PathLike[str] | None = None,
        *,
        response_timeout_s: float = 5.0,
        startup_timeout_s: float | None = None,
        configure_timeout_s: float | None = None,
        gpu_configure_timeout_s: float | None = None,
        close_timeout_s: float = 2.0,
    ) -> None:
        resolved = resolve_native_renderer_path(executable_path)
        if resolved is None:
            raise NativeRendererError("native subtitle renderer executable was not found")
        self.executable_path = resolved
        self.response_timeout_s = max(0.1, float(response_timeout_s))
        self.startup_timeout_s = self._resolved_timeout(startup_timeout_s)
        self.configure_timeout_s = self._resolved_timeout(configure_timeout_s)
        self.gpu_configure_timeout_s = self._resolved_timeout(gpu_configure_timeout_s)
        # 轻量 resize（正常 1ms 量级、含 follower 延迟配置也就秒级）用独立
        # 短超时：sidecar native 楔死时（pause 排空超时→主循环全哑），30s
        # 的全量 configure 超时会让宿主每轮白等半分钟（2026-10 拖大后
        # 永久卡死的恢复延迟放大器）。
        self.gpu_resize_timeout_s = min(self.gpu_configure_timeout_s, 10.0)
        self.close_timeout_s = max(0.1, float(close_timeout_s))
        self._process: subprocess.Popen[str] | None = None
        self._stdout_queue: queue.Queue[str | Exception | None] = queue.Queue()
        self._stderr_tail: deque[str] = deque(maxlen=80)
        self._stdout_noise_tail: deque[str] = deque(maxlen=20)
        self._event_backlog: deque[dict[str, Any]] = deque()
        # 看门狗心跳时间戳：管道线程见到 progress 事件就刷新（float 赋值
        # 原子，无需锁）。sidecar 忙碌时任务内逐段上报、空闲时由存活
        # 定时器上报（暂停/播完/无任务同样喂狗）；时间戳停走 = 真死锁。
        self._last_heartbeat_monotonic: float = 0.0
        # 最近一拍心跳的阶段快照（phase/done/total/at）：GUI 忙碌徽标
        # 显示「卡在哪一段」（场景构建/字形烘焙/描边展开…）。dict 整体
        # 替换发布，跨线程读取无需加锁。
        self._progress_snapshot: dict[str, Any] | None = None
        # 导唱符轮廓表哈希门的进程内记忆（None = 从未发过表，首次必发）。
        # 生命周期与本 sidecar 进程一致：重启即新实例、记忆清零。
        self._last_vector_glyphs_hash: str | None = None
        self._stderr_lock = threading.Lock()
        self._stdout_noise_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._pipe_threads: list[threading.Thread] = []
        # 请求写出（正常微秒级）的存活看门狗：sidecar 主循环楔死时管道会写满，
        # 这里从旁路 abort 掉进程，让阻塞的 write/read 立即返回并走 CPU 回退。
        self._send_state_lock = threading.Lock()
        self._send_started_monotonic = 0.0
        self._send_stall_reported = False
        self._aborted = False
        self._stall_aborted = False
        self._supervisor_stop = threading.Event()
        self._supervisor: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def progress_snapshot(self) -> dict[str, Any] | None:
        """最近一拍 sidecar 心跳的阶段快照（phase/done/total/at）。

        at 为本进程 time.monotonic() 读数；None = 尚未收到任何心跳。
        供 GUI 忙碌徽标显示「卡在哪一段」（场景构建/字形烘焙/描边展开）；
        阶段是否「新鲜」由调用方按 at 判定。
        """
        return self._progress_snapshot

    def last_heartbeat_age_s(self) -> float | None:
        """Seconds since the last sidecar progress heartbeat (None = never)."""

        last = self._last_heartbeat_monotonic
        if not last:
            return None
        return max(time.monotonic() - last, 0.0)

    @property
    def process_id(self) -> int | None:
        """Return the live sidecar PID for diagnostics and stability probes."""
        return self._process.pid if self.is_running and self._process is not None else None

    def start(self) -> dict[str, Any]:
        if self.is_running:
            return {"ok": True, "event": "already_running"}
        if self._aborted:
            raise NativeRendererError(
                "native renderer was aborted; start() refuses to resurrect it"
            )
        with self._send_state_lock:
            self._aborted = False
            self._stall_aborted = False
            self._send_stall_reported = False
            self._send_started_monotonic = 0.0
        started_at = time.monotonic()
        env = self._launch_environment()
        popen_kwargs = _sidecar_subprocess_kwargs()
        max_attempts = 1 + len(_LAUNCH_RETRY_DELAYS_S)
        process: subprocess.Popen[str] | None = None
        for attempt in range(1, max_attempts + 1):
            if self._aborted:
                raise NativeRendererLaunchError(
                    "native renderer was aborted during startup retry"
                )
            try:
                process = subprocess.Popen(
                    [str(self.executable_path)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=1,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    **popen_kwargs,
                )
                break
            except OSError as exc:
                winerror = getattr(exc, "winerror", None)
                meta = _describe_executable_for_log(self.executable_path)
                if attempt < max_attempts and _is_transient_launch_os_error(exc):
                    delay_s = _LAUNCH_RETRY_DELAYS_S[attempt - 1]
                    _log.warning(
                        "sidecar 启动被系统拒绝或占用，%.2fs 后重试（第 %d/%d 次）: "
                        "executable=%s winerror=%s errno=%s err=%s %s",
                        delay_s,
                        attempt,
                        max_attempts,
                        self.executable_path,
                        winerror,
                        exc.errno,
                        exc,
                        meta,
                    )
                    time.sleep(delay_s)
                    continue
                _log.error(
                    "sidecar 启动失败（CreateProcess/Popen 异常，尝试 %d/%d 次）: "
                    "executable=%s winerror=%s errno=%s err=%s %s",
                    attempt,
                    max_attempts,
                    self.executable_path,
                    winerror,
                    exc.errno,
                    exc,
                    meta,
                )
                raise NativeRendererLaunchError(
                    _format_launch_os_error(self.executable_path, exc)
                ) from exc
        assert process is not None
        self._process = process
        self._start_pipe_threads(self._process)
        self._start_supervisor()
        try:
            ready = self._read_response(
                timeout_s=self.startup_timeout_s,
                waiting_for="ready",
            )
        except BaseException as exc:
            elapsed_ms = (time.monotonic() - started_at) * 1000.0
            _log.error(
                "sidecar 等待 ready 失败: executable=%s pid=%s elapsed=%.0fms "
                "timeout=%.1fs err_type=%s err=%s",
                self.executable_path,
                getattr(self._process, "pid", None),
                elapsed_ms,
                self.startup_timeout_s,
                type(exc).__name__,
                exc,
            )
            self._stop_supervisor()
            raise
        if not ready.get("ok"):
            _log.error(
                "sidecar 返回非就绪状态: executable=%s pid=%s ready=%r",
                self.executable_path,
                getattr(self._process, "pid", None),
                ready,
            )
            raise NativeRendererLaunchError(f"native renderer did not become ready: {ready}")
        _log.info(
            "sidecar 启动就绪: executable=%s pid=%s ready=%.0fms backend=%s schema=%s",
            self.executable_path.name,
            getattr(self._process, "pid", None),
            (time.monotonic() - started_at) * 1000.0,
            ready.get("backend", "native"),
            ready.get("schema"),
        )
        return ready

    def _launch_environment(self) -> dict[str, str] | None:
        return _sidecar_environment(self.executable_path)

    def _start_supervisor(self) -> None:
        stop = threading.Event()
        self._supervisor_stop = stop
        thread = threading.Thread(
            target=self._supervisor_loop,
            args=(stop,),
            name="native-renderer-send-watchdog",
            daemon=True,
        )
        self._supervisor = thread
        thread.start()

    def _stop_supervisor(self) -> None:
        stop = self._supervisor_stop
        stop.set()
        thread = self._supervisor
        self._supervisor = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _supervisor_loop(self, stop: threading.Event) -> None:
        """Abort a sidecar whose JSON request cannot even be written out.

        JSON requests are tiny (a few hundred bytes); the only way one can stay
        in flight for a long time is a wedged sidecar that no longer drains its
        stdin.  Aborting unblocks the writer and lets the export retry/fall back.
        """

        grace_s = sidecar_send_stall_grace_s()
        while not stop.wait(1.0):
            process = self._process
            if process is None or process.poll() is not None:
                return
            age_s = self.send_in_flight_age_s()
            if age_s < grace_s:
                continue
            with self._send_state_lock:
                if self._send_stall_reported:
                    return
                self._send_stall_reported = True
            _log.warning(
                "native renderer request write has been blocked for %.0fs; "
                "aborting sidecar so the export can restart it or fall back",
                age_s,
            )
            self.abort(
                reason=f"request write stalled {age_s:.0f}s", stalled=True
            )
            return

    def send_in_flight_age_s(self) -> float:
        """How long the current JSON request write has been blocking (0 = idle)."""

        with self._send_state_lock:
            started = self._send_started_monotonic
        if not started:
            return 0.0
        return max(time.monotonic() - started, 0.0)

    @property
    def stall_aborted(self) -> bool:
        """Whether this sidecar was stopped by a liveness watchdog (restartable)."""

        with self._send_state_lock:
            return bool(self._stall_aborted)

    def abort(self, *, reason: str = "", stalled: bool = False) -> None:
        """Idempotent hard stop used by export watchdogs / user cancellation."""

        with self._send_state_lock:
            if self._aborted:
                return
            self._aborted = True
            self._stall_aborted = bool(stalled)
        _log.warning("native renderer abort: %s", reason or "requested")
        process = self._process
        if process is None:
            self._stop_supervisor()
            return
        try:
            process.terminate()
        except OSError:
            pass
        try:
            process.wait(timeout=1.0)
            return
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            process.kill()
        except OSError:
            pass

    def close(self) -> None:
        process = self._process
        if process is None:
            self._stop_supervisor()
            return
        pipe_threads = list(self._pipe_threads)
        try:
            if process.poll() is None:
                try:
                    self._send({"cmd": "shutdown"})
                except (OSError, NativeRendererError):
                    # sidecar 在 poll() 与写入之间退出：直接走下面的收尸流程。
                    pass
                else:
                    try:
                        self._read_until_event(
                            "shutdown", timeout_s=self.close_timeout_s
                        )
                    except NativeRendererError:
                        pass
        finally:
            self._await_exit(process)
            self._stop_supervisor()
            self._process = None
            for thread in pipe_threads:
                if thread is not threading.current_thread():
                    thread.join(timeout=self.close_timeout_s)
            self._pipe_threads.clear()
            # 显式关闭三根管道并吞掉句柄失效错误：进程已死，若留给 GC 的
            # TextIOWrapper finalizer 去对死管道 flush，Windows 上会以
            # 「Exception ignored in: <_io.TextIOWrapper ...>」+ OSError 22
            # （Invalid argument）在关闭 / 回退路径上刷未捕获栈。
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is None:
                    continue
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    def _await_exit(self, process: subprocess.Popen[str]) -> None:
        """先给 sidecar 自己退干净的时间，逼不得已才 terminate / kill。

        sidecar 应答 ``shutdown`` 时进程还没退：它随后才析构 GPU worker 池，而
        worker 线程此刻可能正持着 QSharedMemory 的系统信号量往共享内存写帧。
        这一步若直接 TerminateProcess，那把跨进程锁就永久留在「已占用」状态，
        本进程接下来的 ``QSharedMemory::detach()`` 会无限期阻塞 —— 导出线程走不
        到 ``ffmpeg.stdin.close()``，ffmpeg 等不到 EOF，导出在最后一帧后死锁。
        """
        if process.poll() is not None:
            process.wait(timeout=0)
            return
        for stop in (None, process.terminate, process.kill):
            if stop is not None:
                stop()
            try:
                process.wait(timeout=self.close_timeout_s)
                return
            except subprocess.TimeoutExpired:
                continue

    def __enter__(self) -> "NativeRendererProcess":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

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

    def start_render_range(
        self,
        timestamps_ms: list[int],
        *,
        generation: int,
        threads: int,
        shm_key: str | None = None,
        ring_slots: int = 3,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "cmd": "render_range",
            "t_ms": [int(t_ms) for t_ms in timestamps_ms],
            "generation": int(generation),
            "threads": int(threads),
            "ring_slots": int(ring_slots),
        }
        if shm_key:
            payload["shm_key"] = shm_key
        self._send(
            payload
        )
        return self._expect_ok(self._read_until_event(
            "range_started", heartbeat_lease_s=heartbeat_lease_s()
        ))

    def cancel_generation(self, generation: int) -> dict[str, Any]:
        self._send({"cmd": "cancel_generation", "generation": int(generation)})
        return self._expect_ok(self._read_until_event("generation_cancelled"))

    def send_cancel_generation(self, generation: int) -> None:
        """Send cancellation without consuming stdout events.

        Preview uses this from the GUI/request side while the worker thread is
        still the sole protocol event reader.
        """
        self._send({"cmd": "cancel_generation", "generation": int(generation)})

    def read_event(self) -> dict[str, Any]:
        if self._event_backlog:
            return self._event_backlog.popleft()
        return self._read_response()

    def _send(self, payload: dict[str, Any]) -> None:
        with self._send_lock:
            process = self._require_process()
            assert process.stdin is not None
            message = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
            with self._send_state_lock:
                if self._aborted:
                    if self._stall_aborted:
                        raise NativeRendererStallError(
                            "native renderer was stopped by the liveness watchdog; "
                            "command not sent"
                        )
                    raise NativeRendererError(
                        "native renderer was aborted; command not sent"
                    )
                self._send_started_monotonic = time.monotonic()
            try:
                process.stdin.write(message)
                process.stdin.flush()
            except (OSError, ValueError) as exc:
                # Windows can report EINVAL instead of BrokenPipeError after
                # the sidecar exits. Preserve the actual failing operation and
                # process status, and use the recoverable protocol error type.
                with self._send_state_lock:
                    stalled = bool(self._stall_aborted)
                error_type = (
                    NativeRendererStallError if stalled else NativeRendererError
                )
                raise error_type(
                    f"native renderer pipe write failed for {payload.get('cmd')!r} "
                    f"({type(exc).__name__}: {exc}); "
                    + self._format_exit_error(process, waiting_for="pipe write")
                ) from exc
            finally:
                with self._send_state_lock:
                    self._send_started_monotonic = 0.0

    def _read_response(
        self,
        *,
        timeout_s: float | None = None,
        waiting_for: str = "protocol response",
    ) -> dict[str, Any]:
        payload = self._read_response_or_none(
            timeout_s=timeout_s, waiting_for=waiting_for
        )
        if payload is None:
            process = self._current_process()
            error_type = (
                NativeRendererStallError
                if self.stall_aborted
                else NativeRendererTimeoutError
            )
            raise error_type(
                self._format_timeout_error(
                    process,
                    timeout_s=self._resolved_timeout(timeout_s),
                    waiting_for=waiting_for,
                )
            )
        return payload

    def _read_response_or_none(
        self,
        *,
        timeout_s: float | None = None,
        waiting_for: str = "protocol response",
    ) -> Optional[dict[str, Any]]:
        """Read one event line; return None on read timeout (no raise)."""
        process = self._current_process()
        effective_timeout_s = self._resolved_timeout(timeout_s)
        deadline = time.monotonic() + effective_timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                line = self._stdout_queue.get(timeout=remaining)
            except queue.Empty:
                return None

            if line is None:
                error_type = (
                    NativeRendererStallError
                    if self.stall_aborted
                    else NativeRendererExitError
                )
                raise error_type(
                    self._format_exit_error(process, waiting_for=waiting_for)
                )
            if isinstance(line, Exception):
                error_type = (
                    NativeRendererStallError
                    if self.stall_aborted
                    else NativeRendererExitError
                )
                raise error_type(
                    f"native renderer stdout read failed ({type(line).__name__}: {line}); "
                    + self._format_exit_error(process, waiting_for=waiting_for)
                ) from line

            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                self._remember_stdout_noise(line)
                continue
            if isinstance(payload, dict) and isinstance(payload.get("event"), str):
                return payload
            self._remember_stdout_noise(line)

    def _read_until_event(
        self,
        event: str,
        *,
        timeout_s: float | None = None,
        heartbeat_lease_s: float | None = None,
    ) -> dict[str, Any]:
        """等待目标事件；``heartbeat_lease_s`` 非 None 时启用看门狗续租。

        sidecar 的长任务（场景构建 / realization 预热 / 逐帧导出）会持续
        上报 progress 心跳（250ms 节流）。每收到一拍就把截止时间续到
        ``now + lease``——「忙碌但在推进」的 sidecar 永不被墙钟超时误杀
        （超时上限 < 合法工作时长的西西弗斯循环由根上关闭）；心跳停滞
        超过租期才判死（真死锁）。progress 是即发即弃遥测，不进积压队列。
        """
        kept: deque[dict[str, Any]] = deque()
        while self._event_backlog:
            payload = self._event_backlog.popleft()
            if payload.get("event") == "progress":
                continue
            if payload.get("event") == event or not payload.get("ok", False):
                self._event_backlog.extendleft(reversed(kept))
                return payload
            kept.append(payload)
        self._event_backlog = kept
        if heartbeat_lease_s is None:
            while True:
                payload = self._read_response(timeout_s=timeout_s, waiting_for=event)
                if payload.get("event") == event or not payload.get("ok", False):
                    return payload
                self._event_backlog.append(payload)
        # 看门狗租期：等待期间心跳时间戳每前进一次，就把截止续到
        # 「最近心跳 + 租期」。sidecar 忙碌（任务内逐段上报）与空闲
        # （存活定时器喂狗，暂停/播完/无任务同样上报）都会推进时间戳；
        # 只有主线程与所有工作线程同时停走（真死锁）才会停滞——超过初
        # 始超时与租期后照常判死，不会被续租掩盖。
        base_deadline = time.monotonic() + self._resolved_timeout(timeout_s)
        last_heartbeat = self._last_heartbeat_monotonic
        deadline = max(base_deadline, last_heartbeat + heartbeat_lease_s)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process = self._current_process()
                raise NativeRendererTimeoutError(
                    self._format_timeout_error(
                        process,
                        timeout_s=self._resolved_timeout(timeout_s),
                        waiting_for=event,
                    )
                )
            payload = self._read_response_or_none(
                timeout_s=remaining, waiting_for=event
            )
            if payload is None:
                if self._last_heartbeat_monotonic > last_heartbeat:
                    last_heartbeat = self._last_heartbeat_monotonic
                    deadline = max(
                        deadline, last_heartbeat + heartbeat_lease_s
                    )
                continue
            if payload.get("event") == event or not payload.get("ok", False):
                return payload
            self._event_backlog.append(payload)

    def _expect_ok(self, response: dict[str, Any]) -> dict[str, Any]:
        if response.get("ok"):
            return response
        raise NativeRendererError(sidecar_diagnostic(str(response.get("error") or response)))

    @staticmethod
    def _response_matches_request(
        response: dict[str, Any], request: dict[str, Any]
    ) -> bool:
        """本次响应是否属于本请求（按回显的身份字段比对）。

        渲染/上屏命令都会回显 ``generation``/``t_ms``/``frame_index``；只要
        请求里带了、响应里也有的身份字段必须逐项相等。仅靠 ``ok=True``
        判定会让「别的命令的响应」被当成本次成功（2026-10 探针：取消确认
        插入响应流后，请求渲染 1000ms 拿到的是渲染 500ms 的成功消息）。
        """
        # 池化渲染事件带 wire 序号（request_serial）：本命令没发过序号，
        # 说明它是 G5 池里另一次提交的完成/丢弃事件，不是本次请求的响应。
        if "request_serial" in response and "request_serial" not in request:
            return False
        for key in ("generation", "t_ms", "frame_index", "request_serial"):
            if key not in request or key not in response:
                continue
            try:
                if int(response[key]) != int(request[key]):
                    return False
            except (TypeError, ValueError):
                return False
        return True

    def _read_command_response(
        self,
        expected_events: set[str],
        *,
        request: dict[str, Any],
        waiting_for: str,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """等待并返回本命令自己的响应（事件类型 + 请求身份双重匹配）。

        读到的其它事件一律进 ``_event_backlog``（供 ``read_event`` /
        ``_read_until_event`` / 渲染调度器继续消费），绝不当作本命令的结果：
        ``send_cancel_generation`` 之类的即发即弃命令会把 ``generation_cancelled``
        确认留在响应流里，盲目取「下一条」会让后续每条命令的响应整体错位。
        """
        deadline = time.monotonic() + self._resolved_timeout(timeout_s)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                process = self._current_process()
                raise NativeRendererTimeoutError(
                    self._format_timeout_error(
                        process,
                        timeout_s=self._resolved_timeout(timeout_s),
                        waiting_for=waiting_for,
                    )
                )
            response = self._read_response(
                timeout_s=remaining, waiting_for=waiting_for
            )
            event = response.get("event")
            if event in expected_events:
                if self._response_matches_request(response, request):
                    return self._expect_ok(response)
                # 身份不匹配：过时/错位的响应（例如上一次同类请求的残留）。
                self._event_backlog.append(response)
                continue
            if event in _ASYNC_EVENT_NAMES:
                # 其它命令的异步事件（取消确认 / 池化渲染完成 / 流控回执）：
                # 不属于本次请求，留给真正的消费者。
                self._event_backlog.append(response)
                continue
            # 事件名既不是本命令的、也不在已知异步集合里：协议级故障
            # （ok=False 的错误也走这里，交由 _expect_ok 抛出）。
            return self._expect_ok(response)

    def _require_process(self) -> subprocess.Popen[str]:
        if self._process is None:
            raise NativeRendererError("native renderer process is not running")
        if not self.is_running:
            error_type = (
                NativeRendererStallError
                if self.stall_aborted
                else NativeRendererExitError
            )
            raise error_type(
                self._format_exit_error(self._process, waiting_for="command write")
            )
        return self._process

    def _current_process(self) -> subprocess.Popen[str]:
        if self._process is None:
            raise NativeRendererError("native renderer process is not running")
        return self._process

    def _start_pipe_threads(self, process: subprocess.Popen[str]) -> None:
        assert process.stdout is not None
        assert process.stderr is not None
        self._stdout_queue = queue.Queue()
        self._stderr_tail.clear()
        self._stdout_noise_tail.clear()
        self._pipe_threads = [
            threading.Thread(
                target=self._enqueue_stdout,
                args=(process.stdout, self._stdout_queue),
                name="native-renderer-stdout",
                daemon=True,
            ),
            threading.Thread(
                target=self._drain_stderr,
                args=(process.stderr,),
                name="native-renderer-stderr",
                daemon=True,
            ),
        ]
        for thread in self._pipe_threads:
            thread.start()

    def _enqueue_stdout(self, stream: Any, output_queue=None) -> None:
        # A previous pipe thread can outlive close()'s bounded join. Its EOF
        # must never enter the queue belonging to a newly started process.
        output_queue = self._stdout_queue if output_queue is None else output_queue
        try:
            for line in iter(stream.readline, ""):
                # progress 心跳是即发即弃遥测：只刷新存活时间戳，不进响
                # 应队列——空闲存活心跳（sidecar 暂停/播完/无任务时的喂狗）
                # 不会在队列里无界堆积，等待侧按时间戳续租（见
                # _read_until_event 的 heartbeat_lease_s）。Compact JSON 的
                # 键序固定，子串判定足够且免去每行完整解析。
                if '"event":"progress"' in line:
                    self._last_heartbeat_monotonic = time.monotonic()
                    try:
                        progress = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(progress, dict) and "phase" in progress:
                        # 阶段快照（GUI 忙碌徽标显示「卡在哪一段」用）：
                        # dict 整体替换发布，读侧无锁拿一致视图。
                        self._progress_snapshot = {
                            "phase": str(progress.get("phase", "")),
                            "done": int(progress.get("done", 0) or 0),
                            "total": int(progress.get("total", 0) or 0),
                            "at": self._last_heartbeat_monotonic,
                        }
                    continue
                output_queue.put(line)
        except (ValueError, OSError) as exc:
            # close() 在 join 超时后会直接关闭管道以解除 readline 阻塞；
            # 此刻读到的是已关闭的文件对象。转送响应读端保留原因：未捕获的线程异常
            # 会送去 threading.excepthook，测试进程里 SUG crash guard 把它
            # 弹成模态错误框，无人点掉就卡死整个套件。
            output_queue.put(exc)
        finally:
            output_queue.put(None)

    def _drain_stderr(self, stream: Any) -> None:
        try:
            for line in iter(stream.readline, ""):
                with self._stderr_lock:
                    self._stderr_tail.append(line.rstrip())
        except (ValueError, OSError):
            # 同 _enqueue_stdout：管道被 close() 关闭时静默退出。
            pass

    def _remember_stdout_noise(self, line: str) -> None:
        with self._stdout_noise_lock:
            self._stdout_noise_tail.append(line.rstrip())

    def _stderr_excerpt(self) -> str:
        with self._stderr_lock:
            return "\n".join(self._stderr_tail)

    def _stdout_noise_excerpt(self) -> str:
        with self._stdout_noise_lock:
            return "\n".join(self._stdout_noise_tail)

    def _resolved_timeout(self, timeout_s: float | None) -> float:
        if timeout_s is None:
            return self.response_timeout_s
        return max(0.1, float(timeout_s))

    def _format_timeout_error(
        self,
        process: subprocess.Popen[str],
        *,
        timeout_s: float,
        waiting_for: str,
    ) -> str:
        return (
            f"native renderer response timed out after {timeout_s:.1f}s "
            f"while waiting for {waiting_for!r} "
            f"(returncode={process.poll()}); stderr_tail={self._stderr_excerpt()!r}; "
            f"pid={getattr(process, 'pid', None)}; executable={str(self.executable_path)!r}; "
            f"last_progress={self._progress_snapshot!r}; "
            f"stdout_noise={self._stdout_noise_excerpt()!r}"
        )

    def _format_exit_error(
        self,
        process: subprocess.Popen[str],
        *,
        waiting_for: str,
    ) -> str:
        # On Windows pipe EOF can precede the process handle becoming signalled.
        # Sampling poll() immediately loses the exception code (returncode=None).
        # Wait only on the failure path, bounded even if a live child closed stdout.
        returncode = process.poll()
        if returncode is None:
            try:
                returncode = process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass
        if returncode is not None:
            for thread in self._pipe_threads:
                if thread is not threading.current_thread():
                    thread.join(timeout=0.05)
        exit_status = str(returncode)
        if returncode is not None:
            exit_status += f", exit_hex=0x{returncode & 0xffffffff:08X}"
        return (
            f"native renderer {'exited' if returncode is not None else 'connection closed while process is still running'} "
            f"while waiting for {waiting_for!r} "
            f"(returncode={exit_status}); stderr_tail={self._stderr_excerpt()!r}; "
            f"pid={getattr(process, 'pid', None)}; executable={str(self.executable_path)!r}; "
            f"last_progress={self._progress_snapshot!r}; "
            f"stdout_noise={self._stdout_noise_excerpt()!r}"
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
