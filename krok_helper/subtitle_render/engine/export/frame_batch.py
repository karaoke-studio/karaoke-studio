"""Shared-memory batch limits used by Skia export and worker benchmarks."""

from __future__ import annotations

import os

from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.native.sidecar import NativeRendererError

_DEFAULT_TARGET_CHUNK_BYTES = 128 * 1024 * 1024
# Stays below the sidecar's 256 MiB ring limit (_NATIVE_MAX_RING_BYTES).
_MAX_CHUNK_BYTES = 240 * 1024 * 1024
# 与 Native SharedFrameRing::HeaderBytes 和 SkiaFrames::range() 保持一致。
_SHARED_FRAME_HEADER_BYTES = 64
_NATIVE_MAX_RING_BYTES = 256 * 1024 * 1024
_NATIVE_MAX_RANGE_FRAMES = 120
_DEFAULT_RING_SLOTS_CAP = 64
_FRAMES_PER_WORKER = 3


def _shared_frame_slot_bytes(width: int, height: int, pixel_format: str) -> int:
    """Return the fixed slot size used by the native Skia shared-memory ring."""
    width = int(width)
    height = int(height)
    if width <= 0 or height <= 0:
        raise NativeRendererError("Skia shared frame dimensions must be positive")
    pixels = width * height
    if pixel_format == "yuva420p":
        if width % 2 or height % 2:
            raise NativeRendererError("YUVA 4:2:0 frames need even dimensions")
        # Y、A 为完整分辨率，U、V 各为四分之一分辨率。
        payload_bytes = pixels * 5 // 2
    elif pixel_format in {"rgba8888", "bgra8888_premultiplied"}:
        payload_bytes = pixels * 4
    else:
        raise NativeRendererError(f"unsupported Skia transfer pixel format: {pixel_format}")
    slot_bytes = _SHARED_FRAME_HEADER_BYTES + payload_bytes
    if slot_bytes > _NATIVE_MAX_RING_BYTES:
        raise NativeRendererError(
            SourceMessage("Skia 共享内存单帧容量超过 256 MiB，请降低导出分辨率")
        )
    return slot_bytes


def native_export_chunk_frames(
    *,
    width: int,
    height: int,
    total_frames: int,
    target_bytes: int | None = None,
    pixel_format: str = "rgba8888",
) -> int:
    """Choose a range size using the actual pixel format and fixed slot header."""
    slot_bytes = _shared_frame_slot_bytes(width, height, pixel_format)
    try:
        raw_target = (
            int(target_bytes)
            if target_bytes is not None
            else int(os.environ.get("KROK_SUBTITLE_NATIVE_EXPORT_CHUNK_BYTES", _DEFAULT_TARGET_CHUNK_BYTES))
        )
    except ValueError:
        raw_target = _DEFAULT_TARGET_CHUNK_BYTES
    # 目标预算允许至少容纳一帧，用户覆盖也不能突破 Native 硬限制。
    budget = min(max(raw_target, slot_bytes), _NATIVE_MAX_RING_BYTES)
    by_bytes = budget // slot_bytes
    return max(1, min(by_bytes, _DEFAULT_RING_SLOTS_CAP, _NATIVE_MAX_RANGE_FRAMES,
                      int(total_frames)))


def _range_frames(
    chunk_frames: int | None,
    *,
    workers: int,
    width: int,
    height: int,
    remaining: int,
    pixel_format: str = "rgba8888",
) -> int:
    slot_bytes = _shared_frame_slot_bytes(width, height, pixel_format)
    native_limit = min(_NATIVE_MAX_RING_BYTES // slot_bytes, _NATIVE_MAX_RANGE_FRAMES)
    if chunk_frames is not None:
        # 显式帧数仍可覆盖默认分块策略，但必须满足 Native 容量和帧数限制。
        return max(1, min(int(chunk_frames), remaining, native_limit))
    base = native_export_chunk_frames(
        width=width, height=height, total_frames=remaining, pixel_format=pixel_format,
    )
    if os.environ.get("KROK_SUBTITLE_NATIVE_EXPORT_CHUNK_BYTES"):
        return base
    # Several frames per worker keep the pool busy until the range's tail.
    # 动态扩展与默认分块使用相同的实际槽布局，包含每槽 64 字节槽头。
    ceiling = max(1, min(_MAX_CHUNK_BYTES // slot_bytes, _DEFAULT_RING_SLOTS_CAP,
                         native_limit))
    return max(1, min(max(base, _FRAMES_PER_WORKER * workers), ceiling, remaining))
