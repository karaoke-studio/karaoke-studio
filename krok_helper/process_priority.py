"""Run heavy background child processes below normal scheduling priority.

Exports use it only when the user turns on low priority export. It keeps
other programs responsive, but costs a lot of speed: on a 16-thread laptop
one minute of a 1080p60 project took 89-95 s instead of 46-50 s, and with
the export confined to 4 logical processors 211 s instead of 113 s.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys

_log = logging.getLogger(__name__)

# Bound at import: tests replace ``subprocess.Popen`` with factories.
_POPEN = subprocess.Popen
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
POSIX_BACKGROUND_NICE = 10


def lower_process_priority(process: subprocess.Popen) -> bool:
    """Lower a child process to below-normal priority; False when it could not be changed.

    Only real ``Popen`` children are touched: the Windows call goes through
    the process handle Python already owns, never through a PID that may by
    now belong to another process.
    """
    if not isinstance(process, _POPEN) or process.poll() is not None:
        return False
    try:
        if sys.platform == "win32":
            return _lower_windows(int(process._handle))
        current = os.getpriority(os.PRIO_PROCESS, process.pid)
        if current < POSIX_BACKGROUND_NICE:
            os.setpriority(os.PRIO_PROCESS, process.pid, POSIX_BACKGROUND_NICE)
        return True
    except (OSError, AttributeError, ValueError) as exc:
        _log.warning("无法降低子进程优先级 pid=%s err=%s", process.pid, exc)
        return False


def _lower_windows(handle: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.SetPriorityClass.restype = wintypes.BOOL
    if not kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS):
        raise OSError(ctypes.get_last_error(), "SetPriorityClass failed")
    return True
