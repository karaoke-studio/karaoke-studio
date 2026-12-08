import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from krok_helper.process_priority import BELOW_NORMAL_PRIORITY_CLASS, POSIX_BACKGROUND_NICE, lower_process_priority


def _priority(process):
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetPriorityClass.argtypes = (wintypes.HANDLE,)
        kernel32.GetPriorityClass.restype = wintypes.DWORD
        return kernel32.GetPriorityClass(int(process._handle))
    return os.getpriority(os.PRIO_PROCESS, process.pid)


@pytest.fixture
def child():
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        yield process
    finally:
        process.kill()
        process.wait()


def test_export_children_run_below_normal_priority(child):
    assert lower_process_priority(child)
    expected = BELOW_NORMAL_PRIORITY_CLASS if sys.platform == "win32" else POSIX_BACKGROUND_NICE
    assert _priority(child) == expected


def test_only_live_popen_children_are_touched(child):
    # Test doubles carry made-up PIDs that may belong to unrelated processes.
    assert not lower_process_priority(SimpleNamespace(pid=os.getpid()))
    child.kill()
    child.wait()
    assert not lower_process_priority(child)
