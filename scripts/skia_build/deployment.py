"""Copy the application-owned native QML module beside the Skia sidecar."""
from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sys


def deploy_preview_module(native_dir: Path, destination: Path, platform: str = sys.platform) -> None:
    module = Path("qml/Krok/SubtitleSkia")
    library = {"win32": "subtitle_skia_preview.dll", "darwin": "libsubtitle_skia_preview.dylib",
               "linux": "libsubtitle_skia_preview.so"}[platform]
    names = ["qmldir", "subtitle_skia_preview.qmltypes", library]
    if platform == "win32":
        names.append("icudtl.dat")
    source = native_dir / module
    missing = [str(source / name) for name in names if not (source / name).is_file()]
    if missing:
        raise FileNotFoundError("Skia 预览模块构建产物缺失：" + "、".join(missing))
    target = destination / module
    target.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copy2(source / name, target / name)
    print(f"Skia preview module deployed: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native_dir", type=Path)
    parser.add_argument("destination", type=Path)
    options = parser.parse_args()
    deploy_preview_module(options.native_dir, options.destination)


if __name__ == "__main__":
    main()
