from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PROJECT_ROOT.parents[1]
SUG_ROOT = REPO_ROOT / "krok_helper" / "lyrics_timing"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def pyinstaller_args(*, clean: bool = False) -> list[str]:
    args = [
        str(PROJECT_ROOT / "main.py"),
        "--name=Updater",
        "--onefile",
        "--windowed",
        "--add-data",
        f"{PROJECT_ROOT / 'i18n' / 'updater.*.qm'}:krok_helper/updater_app/i18n",
        "--noconfirm",
        "--distpath",
        str(PROJECT_ROOT / "dist"),
        "--workpath",
        str(PROJECT_ROOT / "build"),
        "--specpath",
        str(PROJECT_ROOT),
        "--paths",
        str(REPO_ROOT),
        "--paths",
        str(SUG_ROOT),
        # Package initialization installs the SUG directory probe before main.
        # Runtime sys.path changes are not PyInstaller analysis search paths.
        "--paths",
        str(SUG_ROOT / "src"),
        "--hidden-import=strange_uta_game.app_dirs",
        "--collect-submodules=requests",
        "--hidden-import=updater_app.main",
        "--hidden-import=updater_app.gui",
        # Updater v2: HDiffPatch is a small native extension wheel.  Import it
        # through hidden imports so PyInstaller follows the extension module;
        # --collect-all is intentionally avoided (it is easy to mis-scope and
        # once pulled the whole development environment into a 2 GB package).
        "--hidden-import=hdiffpatch",
        "--hidden-import=hdiffpatch._c_extension",
        "--hidden-import=krok_helper.updater_v2",
        "--hidden-import=krok_helper.updater_v2.discovery",
        "--hidden-import=krok_helper.updater_v2.runner",
        "--hidden-import=krok_helper.updater_v2.patch",
        "--hidden-import=krok_helper.updater_v2.install",
        # Updater self-update (docs/auto_update.md §8.4): version constant and the
        # handoff module are imported lazily, so pin them explicitly.
        "--hidden-import=krok_helper.updater_v2.self_update",
        "--hidden-import=krok_helper.log_retention",
        "--hidden-import=krok_helper.updater_app.v2_bridge",
        "--hidden-import=krok_helper.updater_app.version",
        "--hidden-import=PyQt6.QtCore",
        "--hidden-import=PyQt6.QtGui",
        "--hidden-import=PyQt6.QtWidgets",
        "--hidden-import=qfluentwidgets",
        "--hidden-import=requests",
        "--hidden-import=urllib3",
        "--hidden-import=charset_normalizer",
        "--hidden-import=idna",
        "--hidden-import=certifi",
        "--hidden-import=colorsys",
        "--hidden-import=encodings",
        "--hidden-import=encodings.idna",
        "--hidden-import=encodings.utf_8",
        "--hidden-import=encodings.utf_8_sig",
        "--hidden-import=encodings.cp1252",
        "--hidden-import=encodings.cp437",
        "--hidden-import=encodings.cp65001",
        "--hidden-import=encodings.gbk",
        "--hidden-import=encodings.mbcs",
        "--hidden-import=hashlib",
        "--hidden-import=zipfile",
        # Linux packages restore modes and symlinks through this helper.
        "--hidden-import=krok_helper.updater.posix_zip",
        "--hidden-import=tempfile",
        "--hidden-import=ssl",
        "--hidden-import=_ssl",
        "--exclude-module=numpy",
        "--exclude-module=sounddevice",
        "--exclude-module=soundfile",
        "--exclude-module=pedalboard",
        "--exclude-module=av",
        "--exclude-module=pykakasi",
        "--exclude-module=sudachipy",
        "--exclude-module=sudachidict_core",
        "--exclude-module=jaconv",
        "--exclude-module=matplotlib",
        "--exclude-module=scipy",
        # The updater never runs inference, downloads media or manages PyMSS.
        # Build machines may have the full app environment installed; without
        # these excludes a stray import chain can pull multi-GB torch wheels
        # into Updater.exe.
        "--exclude-module=torch",
        "--exclude-module=torchaudio",
        "--exclude-module=torchvision",
        "--exclude-module=transformers",
        "--exclude-module=audio_separator",
        "--exclude-module=yt_dlp",
        "--exclude-module=pymss",
        "--exclude-module=pymss_core",
        "--exclude-module=tkinter",
        "--exclude-module=krok_helper.updater.macos_controller",
        "--exclude-module=krok_helper.updater.macos_transport",
        "--exclude-module=krok_helper.updater.macos_sparkle",
        "--exclude-module=krok_helper.updater.macos_feed",
        "--exclude-module=krok_helper.updater.macos_metadata",
        "--exclude-module=objc",
        "--exclude-module=Foundation",
        "--exclude-module=AppKit",
    ]
    icon = REPO_ROOT / "krok_helper" / "lyrics_timing" / "src" / "strange_uta_game" / "resource" / "icon.ico"
    if icon.exists():
        args.append(f"--icon={icon}")
    if sys.platform.startswith("linux"):
        rthook = REPO_ROOT / "scripts" / "linux_library_path_rthook.py"
        if rthook.exists():
            args.extend(["--runtime-hook", str(rthook)])
    if clean:
        args.append("--clean")
    return args


def _public_key_data_arg(public_key: str) -> str:
    """Persist the Ed25519 trust anchor as data collected into the onefile exe."""
    directory = PROJECT_ROOT / "build" / "updater-v2-public-key"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "public_key.txt"
    path.write_text(public_key.strip() + "\n", encoding="ascii")
    return f"{path}:krok_helper/updater_v2"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Lin-K Lyrics GUI Updater.exe")
    parser.add_argument("--clean", action="store_true", default=False)
    args = parser.parse_args()

    try:
        import PyInstaller.__main__ as pyinstaller
    except ImportError:
        print("Missing pyinstaller. Please install it before building Updater.exe.", file=sys.stderr)
        return 1

    public_key = (
        os.environ.get("KROK_UPDATE_PUBLIC_KEY", "").strip()
        or os.environ.get("KROK_SPARKLE_PUBLIC_ED_KEY", "").strip()
    )
    if public_key:
        # Validate before baking a malformed key into the distributed updater.
        from krok_helper.updater_v2 import signing

        try:
            decoded = signing._decode_b64(public_key, "更新公钥")
        except signing.SignatureError as exc:
            print(f"Invalid v2 update public key: {exc}", file=sys.stderr)
            return 1
        if len(decoded) != 32:
            print("Invalid v2 update public key: expected 32 raw bytes.", file=sys.stderr)
            return 1
        print("Bundling v2 update public key (Ed25519, Sparkle-compatible).")
    else:
        print("No v2 update public key configured; this Updater will fall back to full packages for v2 assets.")

    command_args = pyinstaller_args(clean=args.clean)
    if public_key:
        command_args.extend(["--add-data", _public_key_data_arg(public_key)])
    pyinstaller.run(command_args)
    exe = PROJECT_ROOT / "dist" / ("Updater.exe" if sys.platform == "win32" else "Updater")
    if not exe.exists():
        print(f"Build finished, but {exe} was not found.", file=sys.stderr)
        return 1
    # Missing imports can be warnings only; reject an unusable frozen payload.
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    pyz_toc = archive.open_embedded_archive("PYZ.pyz").toc
    if "strange_uta_game.app_dirs" not in pyz_toc:
        print("Updater.exe is missing strange_uta_game.app_dirs.", file=sys.stderr)
        return 1
    for module in ("krok_helper.updater_v2.self_update", "krok_helper.updater_app.version"):
        if module not in pyz_toc:
            print(f"Updater.exe is missing {module}.", file=sys.stderr)
            return 1
    files = {name.replace("\\", "/") for name in archive.toc}
    for locale in ("en_US", "ja_JP"):
        catalog = f"krok_helper/updater_app/i18n/updater.{locale}.qm"
        if catalog not in files:
            print(f"Updater is missing {catalog}.", file=sys.stderr)
            return 1
    if not any(
        ("hdiffpatch/_c_extension" in name or "hdiffpatch\\_c_extension" in name)
        and name.endswith((".pyd", ".so", ".dylib"))
        for name in files
    ):
        print("Updater is missing the hdiffpatch native extension.", file=sys.stderr)
        return 1
    if public_key and "krok_helper/updater_v2/public_key.txt" not in files:
        print("Updater is missing the bundled v2 public key.", file=sys.stderr)
        return 1
    print(f"Built {exe} ({exe.stat().st_size / 1024 / 1024:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

