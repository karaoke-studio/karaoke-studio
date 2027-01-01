"""工作台和内嵌 SUG 都有 tests 目录，收集用例时不能依赖导入顺序。"""

import os
from pathlib import Path
import subprocess
import sys


def test_collect_workbench_helpers_with_sug_on_pythonpath(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    # 在全新进程中让 SUG 的常规 tests 包从一开始就可见。
    monkeypatch.setenv("PYTHONPATH", str(root / "krok_helper" / "lyrics_timing"), prepend=os.pathsep)
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "--collect-only", "-q",
            "tests/test_updater_v2_runner.py", "tests/test_alignment_settings_fragment.py",
        ],
        cwd=root, capture_output=True, text=True, errors="replace", timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
