"""scripts/build_parts.py 的单元测试（canonical tree + all-in-one package）。"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import zipfile
from pathlib import Path

import pytest


_SPEC = importlib.util.spec_from_file_location(
    "build_parts", Path(__file__).resolve().parents[1] / "scripts" / "build_parts.py"
)
build_parts = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(build_parts)


def _make_zip(path: Path, entries: dict[str, bytes], reverse: bool = False) -> Path:
    names = sorted(entries, reverse=reverse)
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
        for name in names:
            zf.writestr(name, entries[name])
    return path


# ── 内容哈希：与 updater_app/main.py 的 _content_hash_of_zip 同一契约 ──


def test_content_hash_ignores_zip_metadata(tmp_path) -> None:
    entries = {"a/x.txt": b"hello", "b/y.bin": b"\x00\x01"}
    z1 = _make_zip(tmp_path / "one.zip", entries)
    z2 = _make_zip(tmp_path / "two.zip", entries, reverse=True)  # 写入顺序不同
    assert build_parts.content_hash_of_zip(z1) == build_parts.content_hash_of_zip(z2)

    z3 = _make_zip(tmp_path / "three.zip", {**entries, "a/x.txt": b"changed"})
    assert build_parts.content_hash_of_zip(z1) != build_parts.content_hash_of_zip(z3)


def test_content_hash_matches_shipped_updater_implementation(tmp_path) -> None:
    """KS 生成端与 SUG Updater 消费端必须逐字节同一算法。"""
    sug_root = Path(__file__).resolve().parents[1] / "krok_helper" / "lyrics_timing"
    sys.path.insert(0, str(sug_root))
    try:
        from updater_app.main import _content_hash_of_zip as updater_hash
    finally:
        sys.path.remove(str(sug_root))
    z = _make_zip(tmp_path / "x.zip", {"_internal/a.dll": b"AA", "app.exe": b"BB"})
    assert build_parts.content_hash_of_zip(z) == updater_hash(z)


# ── targets 计算与 part zip 布局 ─────────────────────────────────────


def _make_app_dir(tmp_path: Path) -> Path:
    app = tmp_path / build_parts.APP_DIR_NAME
    (app / "_internal" / "krok_helper" / "assets").mkdir(parents=True)
    (app / "_internal" / "strange_uta_game" / "config").mkdir(parents=True)
    (app / "_internal" / "PyQt6").mkdir(parents=True)
    (app / build_parts.APP_EXE_NAME).write_bytes(b"EXE")
    # 改名前的兼容副本：存量客户端的 Updater 靠它校验更新包并重启
    (app / build_parts.LEGACY_APP_EXE_NAME).write_bytes(b"EXE")
    (app / "Updater.exe").write_bytes(b"UPD")
    (app / "krok_subtitle_renderer.exe").write_bytes(b"GPU")
    for name in (build_parts.SKIA_RENDERER_EXE_NAME, build_parts.SKIA_ICU_DATA_NAME, *build_parts.ROOT_VC_RUNTIME_NAMES):
        (app / name).write_bytes(b"NATIVE")
    preview = app / build_parts.SKIA_PREVIEW_TARGET
    preview.mkdir(parents=True)
    (preview / "qmldir").write_text("module Krok.SubtitleSkia", encoding="utf-8")
    (preview / "subtitle_skia_preview.qmltypes").write_bytes(b"TYPES")
    (preview / "subtitle_skia_preview.dll").write_bytes(b"PREVIEW")
    (preview / "icudtl.dat").write_bytes(b"ICU")
    (app / "_internal" / "base_library.zip").write_bytes(b"LIB")
    (app / "_internal" / "PyQt6" / "Qt6Core.dll").write_bytes(b"QT")
    (app / "_internal" / "krok_helper" / "assets" / "logo.ico").write_bytes(b"ICO")
    (app / "_internal" / "strange_uta_game" / "config" / "c.json").write_bytes(b"{}")
    (app / "_internal" / ".installed_manifest.json").write_text("{}", encoding="utf-8")
    return app


def test_runtime_targets_exclude_app_owned_entries(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    targets = build_parts.compute_runtime_targets(app)
    assert "_internal/PyQt6" in targets
    assert "_internal/base_library.zip" in targets
    assert "_internal/krok_helper" not in targets
    assert "_internal/strange_uta_game" not in targets
    assert "_internal/.installed_manifest.json" not in targets


def test_pack_full_zip_keeps_single_top_dir(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    zip_path = tmp_path / "full.zip"
    build_parts.pack_full_zip(zip_path, app)
    with zipfile.ZipFile(str(zip_path)) as zf:
        names = zf.namelist()
    assert names and all(n.startswith(f"{build_parts.APP_DIR_NAME}/") for n in names)


# ── canonical release tree：同一次构建只产生一份 runtime 字节 ─────────


def test_release_files_index_is_written_from_canonical_tree(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    runtime_targets = build_parts.compute_runtime_targets(app)
    tree = build_parts.materialize_release_tree(
        app,
        tmp_path / "release",
        app_targets=build_parts.APP_TARGETS,
        runtime_targets=runtime_targets,
    )
    index = build_parts.write_release_files_index(tree, tmp_path / "files.json")
    payload = json.loads(index.read_text(encoding="utf-8"))
    assert build_parts.APP_EXE_NAME in payload
    assert "_internal/krok_helper/qml/Krok/SubtitleSkia/subtitle_skia_preview.dll" in payload
    assert "_internal/PyQt6/Qt6Core.dll" in payload
    assert "_internal/.installed_manifest.json" not in payload


# ── 清单结构 ────────────────────────────────────────────────────────


def test_derived_manifest_name_matches_shipped_updater_rule() -> None:
    """存量 Updater 的派生规则算出的名字必须等于我们上传的 manifest 名。"""
    asset = "KaraokeStudio-windows.zip"
    derived = asset.replace("StrangeUtaGame", "manifest", 1).replace(".zip", ".json")
    assert derived == f"{build_parts.ASSET_BASE}.json"
    assert derived == build_parts.BOOTSTRAP_MANIFEST_NAME


def test_updater_bootstrap_part_contains_only_the_updater(tmp_path) -> None:
    """v1→v2 引导包只承载 Updater.exe，清单 schema 要让旧 Updater 回退全量。"""
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / build_parts.UPDATER_EXE_NAME).write_bytes(b"new-updater")
    dist = tmp_path / "dist"
    dist.mkdir()

    manifest_path, part = build_parts.write_updater_bootstrap(dist, tree, "9.9.9")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["schema"] == build_parts.BOOTSTRAP_MANIFEST_SCHEMA
    assert manifest["schema"] > build_parts.MANIFEST_SCHEMA
    assert manifest["version"] == "9.9.9"
    assert set(manifest["parts"]) == {"app"}
    app = manifest["parts"]["app"]
    assert app["asset"] == build_parts.UPDATER_PART_ASSET
    assert app["size"] == part.stat().st_size
    assert app["sha256"] == build_parts.content_hash_of_zip(part)
    assert app["targets"] == [build_parts.UPDATER_EXE_NAME]

    with zipfile.ZipFile(str(part)) as archive:
        names = [info.filename for info in archive.infolist() if not info.is_dir()]
    assert names == [build_parts.UPDATER_EXE_NAME]

    build_parts.verify_updater_bootstrap(dist, "9.9.9")


def test_updater_bootstrap_verification_rejects_extra_payload(tmp_path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / build_parts.UPDATER_EXE_NAME).write_bytes(b"new-updater")
    dist = tmp_path / "dist"
    dist.mkdir()
    build_parts.write_updater_bootstrap(dist, tree, "9.9.9")

    part = dist / build_parts.UPDATER_PART_ASSET
    with zipfile.ZipFile(str(part), "a") as archive:
        archive.writestr("extra.dll", b"nope")
    manifest_path = dist / build_parts.BOOTSTRAP_MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["parts"]["app"]["size"] = part.stat().st_size
    manifest["parts"]["app"]["sha256"] = build_parts.content_hash_of_zip(part)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(SystemExit):
        build_parts.verify_updater_bootstrap(dist, "9.9.9")


def test_main_emits_single_all_in_one_package(tmp_path, monkeypatch) -> None:
    app = _make_app_dir(tmp_path)
    (app / build_parts.LEGACY_APP_EXE_NAME).unlink()
    dist = tmp_path / "dist"
    dist.mkdir()
    shutil.copytree(app, dist / build_parts.APP_DIR_NAME)
    monkeypatch.setattr(build_parts, "read_app_version", lambda: "9.9.9")

    assert build_parts.main(["--dist-root", str(dist)]) == 0
    names = {path.name for path in dist.iterdir()}
    assert "KaraokeStudio-windows.zip" in names
    assert "KaraokeStudio-windows.zip.sha256" in names
    assert build_parts.RELEASE_FILES_INDEX in names
    assert build_parts.BOOTSTRAP_MANIFEST_NAME in names
    assert build_parts.UPDATER_PART_ASSET in names
    assert "KaraokeStudio-windows-app.zip" not in names
    assert "KaraokeStudio-windows-runtime.zip" not in names
    payload = json.loads((dist / build_parts.RELEASE_FILES_INDEX).read_text(encoding="utf-8"))
    assert build_parts.APP_EXE_NAME in payload


def test_arm64_package_is_separate_and_has_no_v1_bootstrap(tmp_path, monkeypatch) -> None:
    app = _make_app_dir(tmp_path)
    (app / build_parts.LEGACY_APP_EXE_NAME).unlink()
    dist = tmp_path / "dist"
    dist.mkdir()
    shutil.copytree(app, dist / build_parts.APP_DIR_NAME)
    (dist / build_parts.APP_DIR_NAME / "vcruntime140_1.dll").unlink(missing_ok=True)
    monkeypatch.setattr(build_parts, "read_app_version", lambda: "9.9.9")

    assert build_parts.main(["--platform", "windows-arm64", "--dist-root", str(dist)]) == 0
    names = {path.name for path in dist.iterdir() if path.is_file()}
    assert names == {
        "KaraokeStudio-windows-arm64.zip",
        "KaraokeStudio-windows-arm64.zip.sha256",
        build_parts.RELEASE_FILES_INDEX,
    }


def test_platform_names_agree_between_packaging_and_updating() -> None:
    from scripts import build_delta

    for platform, (asset_base, _) in build_parts.PLATFORMS.items():
        assert build_delta.ASSET_BASES[platform] == asset_base


def test_arm64_package_rejects_x64_libraries_except_emulated_tools(tmp_path) -> None:
    from scripts import check_package_arch

    def binary(name: str, machine: int) -> None:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"MZ".ljust(60, b"\0") + (64).to_bytes(4, "little")
                         + b"PE\0\0" + machine.to_bytes(2, "little"))

    binary("Lin-K Lyrics.exe", 0xAA64)
    binary("_internal/tools/aria2/aria2c.exe", 0x8664)
    assert check_package_arch.main([str(tmp_path)]) == 0
    binary("_internal/strange_uta_game/bass/x64/bass.dll", 0x8664)
    assert check_package_arch.foreign_binaries(tmp_path) == [
        "_internal/strange_uta_game/bass/x64/bass.dll (x64)"]
    assert check_package_arch.main([str(tmp_path)]) == 1


def test_arm64_lock_swaps_only_pedalboard() -> None:
    import importlib

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    sys.path.insert(0, scripts_dir)
    try:
        build_env = importlib.import_module("build_env")
    finally:
        sys.path.remove(scripts_dir)
    lock = build_env.LOCK_FILE.read_text(encoding="utf-8")

    def pins(text: str) -> set[str]:
        return {line.split(" ")[0] for line in text.splitlines() if line[:1].isalnum()}

    filtered = build_env._without_pedalboard(lock)
    assert pins(lock) - pins(filtered) == {f"pedalboard=={build_env.build_pedalboard_arm64.VERSION}"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows package layout")
@pytest.mark.parametrize("interpreter,required", [("win-amd64", True), ("win-arm64", False)])
def test_updater_requires_the_x64_only_runtime_just_on_x64(interpreter, required) -> None:
    """The ARM64 package has no vcruntime140_1.dll; its updater must still accept it."""
    import subprocess

    code = (
        "import sysconfig; sysconfig.get_platform = lambda: %r\n"
        "from krok_helper.updater_app import main\n"
        "print('vcruntime140_1.dll' in main.REQUIRED_ROOT_PAYLOAD)" % interpreter
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=60,
    )
    assert result.stdout.strip() == str(required), result.stderr
