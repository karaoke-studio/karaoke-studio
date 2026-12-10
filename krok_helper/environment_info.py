"""本机环境探测：启动日志与诊断包共用同一份实现。

放在这里而不是各自的模块里，是为了让 ``logging_config`` 的启动概览行和
``diagnostics_bundle`` 的 ``system.json`` 不会因为两份查询代码漂移而给出
互相矛盾的内存数字。
"""

from __future__ import annotations

import os
import platform

__all__ = ["cpu_description", "total_memory_bytes"]


def cpu_description() -> str:
    """Best-effort CPU name; never raises."""

    try:
        return (platform.processor() or platform.machine() or "unknown").strip()
    except Exception:  # noqa: BLE001 - 环境探测不能挡住启动
        return "unknown"


def total_memory_bytes() -> int | None:
    """Total physical memory in bytes, or ``None`` when the query fails."""

    try:
        if os.name == "nt":
            import ctypes

            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys)
            return None
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except Exception:  # noqa: BLE001
        return None
