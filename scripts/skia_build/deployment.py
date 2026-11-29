"""Copy the application-owned native QML module beside the Skia sidecar."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys

MODULE = Path("qml/Krok/SubtitleSkia")
LIBRARIES = {"win32": "subtitle_skia_preview.dll", "darwin": "libsubtitle_skia_preview.dylib",
             "linux": "libsubtitle_skia_preview.so"}


def _module_files(native_dir: Path, platform: str) -> tuple[Path, str, list[str]]:
    library = LIBRARIES[platform]
    data = ["qmldir", "subtitle_skia_preview.qmltypes"]
    if platform == "win32":
        data.append("icudtl.dat")
    source = native_dir / MODULE
    missing = [str(source / name) for name in [*data, library] if not (source / name).is_file()]
    if missing:
        raise FileNotFoundError("Skia 预览模块构建产物缺失：" + "、".join(missing))
    return source, library, data


def deploy_preview_module(native_dir: Path, destination: Path, platform: str = sys.platform) -> None:
    source, library, data = _module_files(native_dir, platform)
    target = destination / MODULE
    target.mkdir(parents=True, exist_ok=True)
    for name in [*data, library]:
        shutil.copy2(source / name, target / name)
    print(f"Skia preview module deployed: {target}")


def deploy_macos_bundle_module(native_dir: Path, app: Path) -> None:
    """Deploy into a .app so it can be signed.

    Contents/MacOS may only hold code, and code directories may not hold plain
    data files. Like PyInstaller's own Qt QML layout, the plugin lives in
    Contents/Frameworks/qml and its data files live in Contents/Resources/qml,
    linked back into the module directory with relative symlinks.
    """
    source, library, data = _module_files(native_dir, "darwin")
    contents = app / "Contents"
    code_dir = contents / "Frameworks" / MODULE
    data_dir = contents / "Resources" / MODULE
    code_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / library, code_dir / library)
    for name in data:
        shutil.copy2(source / name, data_dir / name)
        link = code_dir / name
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(os.path.relpath(data_dir / name, code_dir))
    print(f"Skia preview module deployed: {code_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native_dir", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--macos-bundle", action="store_true",
                        help="destination is a .app bundle; use the signable bundle layout")
    options = parser.parse_args()
    if options.macos_bundle:
        deploy_macos_bundle_module(options.native_dir, options.destination)
    else:
        deploy_preview_module(options.native_dir, options.destination)


if __name__ == "__main__":
    main()
