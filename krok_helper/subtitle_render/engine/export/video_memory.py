"""Live device-wide dedicated memory on the adapter selected by Skia."""

from __future__ import annotations

import ctypes
import sys
from contextlib import ExitStack
from typing import Callable

from .encoder_probe import _dxgi_adapters


def video_memory_reader(adapter: str, resources: ExitStack) -> Callable[[], int | None] | None:
    """Unknown adapters and unified memory devices keep the system RAM guard."""
    if not adapter:
        return None
    try:
        if sys.platform == "win32":
            return _windows_reader(adapter, resources)
        if sys.platform.startswith("linux") and "nvidia" in adapter.lower():
            return _nvml_reader(adapter, resources)
    except (AttributeError, OSError, ValueError):
        return None
    return None


def _windows_reader(adapter: str, resources: ExitStack):
    # QueryVideoMemoryInfo in Python would measure the wrong process. The
    # adapter counter includes the sidecar, FFmpeg and unrelated applications.
    matches = [(size, luid) for _, name, size, luid in _dxgi_adapters()
               if name.casefold() == adapter.casefold()]
    if len(matches) != 1:
        return None
    capacity, luid = matches[0]
    if capacity < 1024 ** 3:  # small UMA carve-outs aren't a dedicated heap
        return None
    pdh = ctypes.WinDLL("pdh")
    query = ctypes.c_void_p()
    counter = ctypes.c_void_p()
    if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)):
        return None
    resources.callback(pdh.PdhCloseQuery, query)
    path = rf"\GPU Adapter Memory({luid}_phys_0)\Dedicated Usage"
    if pdh.PdhAddEnglishCounterW(query, path, None, ctypes.byref(counter)):
        return None

    class Value(ctypes.Structure):
        _fields_ = [("status", ctypes.c_uint32), ("bytes", ctypes.c_int64)]

    def read():
        value = Value()
        if pdh.PdhCollectQueryData(query):
            return None
        if pdh.PdhGetFormattedCounterValue(counter, 0x400, None, ctypes.byref(value)):  # PDH_FMT_LARGE
            return None
        if value.status not in (0, 1) or value.bytes < 0:
            return None
        return max(0, capacity - value.bytes)

    return read


def _nvml_reader(adapter: str, resources: ExitStack):
    nvml = ctypes.CDLL("libnvidia-ml.so.1")
    if nvml.nvmlInit_v2():
        return None
    resources.callback(nvml.nvmlShutdown)
    count = ctypes.c_uint()
    if nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)):
        return None
    matches = []
    for index in range(count.value):
        handle = ctypes.c_void_p()
        name = ctypes.create_string_buffer(128)
        if nvml.nvmlDeviceGetHandleByIndex_v2(index, ctypes.byref(handle)):
            continue
        if not nvml.nvmlDeviceGetName(handle, name, len(name)) and name.value.decode() == adapter:
            matches.append(handle)
    if len(matches) != 1:
        return None

    class Memory(ctypes.Structure):
        _fields_ = [(key, ctypes.c_uint64) for key in ("total", "free", "used")]

    get_memory = nvml.nvmlDeviceGetMemoryInfo

    def read():
        memory = Memory()
        return None if get_memory(matches[0], ctypes.byref(memory)) else memory.free

    return read
