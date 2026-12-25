"""Stage and check the SUG sources used by the external macOS AI interpreter."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path


def stage_worker(package: Path, root: Path) -> None:
    # SUG treats interactive timing and playback as optional in headless runtimes.
    # Leaving them out also avoids Qt/BASS imports if Studio itself supplies Qt.
    for source in (*package.glob("*.py"), *(package / "backend").rglob("*.py")):
        rel = source.relative_to(package)
        if rel == Path("backend/application/timing_service.py") or rel.is_relative_to(
            "backend/infrastructure/audio"
        ):
            continue
        target = root / "strange_uta_game" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def check_worker(root: Path) -> None:
    # Like the external client, prefer the interpreter's own site-packages.
    # The packaging venv includes Qt and pedalboard, so a stray import is visible.
    sys.path.append(str(root))
    from strange_uta_game.backend.application.ai_timing.worker import __main__ as worker

    if not Path(worker.__file__).resolve().is_relative_to(root):
        raise SystemExit(f"Unexpected AI worker source: {worker.__file__}")
    for name in ("PyQt6.QtCore", "pedalboard", "pedalboard_native", "strange_uta_game.backend.infrastructure.audio"):
        if name in sys.modules:
            raise SystemExit(f"Unexpected AI worker dependency: {name}")


if __name__ == "__main__":
    source_package, worker_root = (Path(arg).resolve() for arg in sys.argv[1:])
    stage_worker(source_package, worker_root)
    check_worker(worker_root)
