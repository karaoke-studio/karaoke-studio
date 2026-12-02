"""scripts/build_parts.py 的单元测试（Phase 2 增量分包）。"""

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


def test_pack_part_zip_uses_app_relative_arcnames(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    zip_path = tmp_path / "app-part.zip"
    build_parts.pack_part_zip(zip_path, app, build_parts.APP_TARGETS)
    with zipfile.ZipFile(str(zip_path)) as zf:
        names = set(zf.namelist())
    assert build_parts.APP_EXE_NAME in names
    # 兼容副本只在迁移期（< 4.4.0，build_parts 版本闸）进 app part：迁移期漏了它，
    # 增量更新的 orphan cleanup 会把存量用户安装目录里的旧名 EXE 删掉，旧 Updater
    # 更新完就重启不起来；停发后则必须不在（targets 有而本地缺文件会让 part 构建失败）。
    assert (build_parts.LEGACY_APP_EXE_NAME in names) is build_parts.SHIP_LEGACY_APP_EXE
    assert "Updater.exe" in names
    assert "krok_subtitle_renderer.exe" in names
    assert "qml/Krok/SubtitleSkia/subtitle_skia_preview.dll" in names
    assert "qml/Krok/SubtitleSkia/icudtl.dat" in names
    assert "_internal/krok_helper/assets/logo.ico" in names
    assert not any(n.startswith(f"{build_parts.APP_DIR_NAME}/") for n in names)


def test_pack_app_part_rejects_missing_native_renderer(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    (app / "krok_subtitle_renderer.exe").unlink()

    with pytest.raises(SystemExit, match="krok_subtitle_renderer.exe"):
        build_parts.pack_part_zip(
            tmp_path / "app-part.zip",
            app,
            build_parts.APP_TARGETS,
        )


def test_pack_app_part_rejects_missing_native_preview_module(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    for file in (app / build_parts.SKIA_PREVIEW_TARGET).iterdir():
        file.unlink()
    (app / build_parts.SKIA_PREVIEW_TARGET).rmdir()
    with pytest.raises(SystemExit, match='qml/Krok/SubtitleSkia'):
        build_parts.pack_part_zip(tmp_path / 'app.zip', app, build_parts.APP_TARGETS)


def test_pack_full_zip_keeps_single_top_dir(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    zip_path = tmp_path / "full.zip"
    build_parts.pack_full_zip(zip_path, app)
    with zipfile.ZipFile(str(zip_path)) as zf:
        names = zf.namelist()
    assert names and all(n.startswith(f"{build_parts.APP_DIR_NAME}/") for n in names)


# ── canonical release tree：同一次构建只产生一份 runtime 字节 ─────────


def test_materialize_release_tree_prefers_reused_runtime_bytes(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    runtime_targets = build_parts.compute_runtime_targets(app)
    runtime_zip = tmp_path / "prev-runtime.zip"
    build_parts.pack_part_zip(runtime_zip, app, runtime_targets)
    # Simulate the fresh build having a different runtime file while the
    # published part is reused from the previous release.
    (app / "_internal" / "PyQt6" / "Qt6Core.dll").write_bytes(b"FRESH-RUNTIME")

    tree = build_parts.materialize_release_tree(
        app,
        tmp_path / "release",
        app_targets=build_parts.APP_TARGETS,
        runtime_targets=runtime_targets,
        runtime_source_zip=runtime_zip,
    )
    assert (tree / "_internal" / "PyQt6" / "Qt6Core.dll").read_bytes() == b"QT"
    assert (tree / build_parts.APP_EXE_NAME).read_bytes() == b"EXE"


def test_reused_runtime_with_new_file_fails_loudly(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    runtime_targets = build_parts.compute_runtime_targets(app)
    runtime_zip = tmp_path / "prev-runtime.zip"
    build_parts.pack_part_zip(runtime_zip, app, runtime_targets)
    (app / "_internal" / "PyQt6" / "new-component.dll").write_bytes(b"NEW")

    with pytest.raises(SystemExit, match="runtime"):
        build_parts.materialize_release_tree(
            app,
            tmp_path / "release",
            app_targets=build_parts.APP_TARGETS,
            runtime_targets=runtime_targets,
            runtime_source_zip=runtime_zip,
        )


def test_release_files_index_is_written_from_canonical_tree(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    runtime_targets = build_parts.compute_runtime_targets(app)
    tree = build_parts.materialize_release_tree(
        app,
        tmp_path / "release",
        app_targets=build_parts.APP_TARGETS,
        runtime_targets=runtime_targets,
        runtime_source_zip=None,
    )
    index = build_parts.write_release_files_index(tree, tmp_path / "files.json")
    payload = json.loads(index.read_text(encoding="utf-8"))
    assert build_parts.APP_EXE_NAME in payload
    assert "_internal/PyQt6/Qt6Core.dll" in payload
    assert "_internal/.installed_manifest.json" not in payload


# ── runtime 复用决策 ────────────────────────────────────────────────


def _write_prev(prev_dir: Path, runtime_zip_entries: dict[str, bytes], pkgs: dict, freeze: str) -> None:
    prev_dir.mkdir(parents=True, exist_ok=True)
    rt = _make_zip(prev_dir / "KaraokeStudio-windows-runtime.zip", runtime_zip_entries)
    manifest = {
        "version": "3.1.7.4",
        "schema": 1,
        "parts": {
            "app": {"asset": "a", "sha256": "x", "size": 1, "targets": []},
            "runtime": {
                "asset": rt.name,
                "sha256": build_parts.content_hash_of_zip(rt),
                "size": rt.stat().st_size,
                "targets": ["_internal/PyQt6"],
            },
        },
        "build": {
            "dist_packages": pkgs,
            "freeze_hash": freeze,
            "runtime_profile": build_parts.RUNTIME_PROFILE,
        },
    }
    (prev_dir / "KaraokeStudio-windows.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )


def test_reuse_runtime_when_fingerprints_match(tmp_path) -> None:
    prev = tmp_path / "prev"
    entries = {"_internal/PyQt6/Qt6Core.dll": b"QT"}
    pkgs = {"numpy": "2.4.6"}
    _write_prev(prev, entries, pkgs, "abc")
    out = tmp_path / "KaraokeStudio-windows-runtime.zip"
    got = build_parts.try_reuse_runtime(prev, out, pkgs, "abc", require_reuse=True)
    assert got is not None
    assert out.exists()
    assert build_parts.content_hash_of_zip(out) == got


@pytest.mark.parametrize(
    ("pkgs_now", "freeze_now"),
    [
        ({"numpy": "2.4.7"}, "abc"),  # dist-info 版本变化
        ({"numpy": "2.4.6"}, "zzz"),  # freeze 指纹变化
        ({"numpy": "2.4.6"}, ""),  # freeze 缺失（保守重打）
    ],
)
def test_rebuild_runtime_when_fingerprint_differs(tmp_path, pkgs_now, freeze_now) -> None:
    prev = tmp_path / "prev"
    _write_prev(prev, {"a": b"1"}, {"numpy": "2.4.6"}, "abc")
    out = tmp_path / "rt.zip"
    assert build_parts.try_reuse_runtime(prev, out, pkgs_now, freeze_now, require_reuse=False) is None


def test_reuse_without_prev_manifest_is_fresh_build(tmp_path) -> None:
    out = tmp_path / "rt.zip"
    assert build_parts.try_reuse_runtime(tmp_path / "prev", out, {"n": "1"}, "abc", require_reuse=True) is None


@pytest.mark.parametrize("previous_profile", [None, "youtube-ejs-deno-v5"])
def test_rebuild_runtime_when_profile_is_missing_or_outdated(tmp_path, previous_profile) -> None:
    prev = tmp_path / "prev"
    _write_prev(prev, {"a": b"1"}, {"numpy": "2.4.6"}, "abc")
    manifest_path = prev / "KaraokeStudio-windows.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if previous_profile is None:
        del manifest["build"]["runtime_profile"]
    else:
        manifest["build"]["runtime_profile"] = previous_profile
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert build_parts.try_reuse_runtime(
        prev, tmp_path / "rt.zip", {"numpy": "2.4.6"}, "abc", require_reuse=True
    ) is None


def test_require_reuse_fails_when_zip_missing(tmp_path) -> None:
    prev = tmp_path / "prev"
    _write_prev(prev, {"a": b"1"}, {"numpy": "2.4.6"}, "abc")
    (prev / "KaraokeStudio-windows-runtime.zip").unlink()
    with pytest.raises(SystemExit):
        build_parts.try_reuse_runtime(prev, tmp_path / "rt.zip", {"numpy": "2.4.6"}, "abc", require_reuse=True)


def test_require_reuse_fails_on_corrupted_prev_zip(tmp_path) -> None:
    prev = tmp_path / "prev"
    _write_prev(prev, {"a": b"1"}, {"numpy": "2.4.6"}, "abc")
    _make_zip(prev / "KaraokeStudio-windows-runtime.zip", {"a": b"tampered"})
    with pytest.raises(SystemExit):
        build_parts.try_reuse_runtime(prev, tmp_path / "rt.zip", {"numpy": "2.4.6"}, "abc", require_reuse=True)


# ── 清单结构 ────────────────────────────────────────────────────────


def test_manifest_and_installed_manifest_contract(tmp_path) -> None:
    app = _make_app_dir(tmp_path)
    app_zip = _make_zip(tmp_path / "KaraokeStudio-windows-app.zip", {"Karaoke Studio.exe": b"E"})
    parts = {
        "app": build_parts.part_payload(app_zip, build_parts.APP_TARGETS, "h1"),
        "runtime": build_parts.part_payload(app_zip, ["_internal/PyQt6"], "h2"),
    }
    local = build_parts.write_installed_manifest(app, "9.9.9", parts)
    payload = json.loads(local.read_text(encoding="utf-8"))
    assert payload["schema"] == 1
    assert payload["parts"]["app"]["sha256"] == "h1"
    assert payload["parts"]["app"]["targets"] == build_parts.APP_TARGETS
    assert "installed_at" in payload

    full = _make_zip(tmp_path / "KaraokeStudio-windows.zip", {"Karaoke Studio/x": b"1"})
    manifest_path = build_parts.write_release_manifest(
        tmp_path, "9.9.9", parts, full, {"numpy": "2.4.6"}, "abc"
    )
    assert manifest_path.name == "KaraokeStudio-windows.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["schema"] == 1
    assert data["full"]["asset"] == "KaraokeStudio-windows.zip"
    assert data["parts"]["runtime"]["sha256"] == "h2"
    assert data["build"]["dist_packages"] == {"numpy": "2.4.6"}
    assert data["build"]["runtime_profile"] == build_parts.RUNTIME_PROFILE


def test_derived_manifest_name_matches_shipped_updater_rule() -> None:
    """存量 Updater 的派生规则算出的名字必须等于我们上传的 manifest 名。"""
    asset = "KaraokeStudio-windows.zip"
    derived = asset.replace("StrangeUtaGame", "manifest", 1).replace(".zip", ".json")
    assert derived == f"{build_parts.ASSET_BASE}.json"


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
    assert "KaraokeStudio-windows.json" not in names
    assert "KaraokeStudio-windows-app.zip" not in names
    assert "KaraokeStudio-windows-runtime.zip" not in names
    payload = json.loads((dist / build_parts.RELEASE_FILES_INDEX).read_text(encoding="utf-8"))
    assert build_parts.APP_EXE_NAME in payload
