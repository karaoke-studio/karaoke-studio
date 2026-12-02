"""All-in-one 发布包：canonical release tree + 唯一完整 zip + 文件哈希索引。

在 ``scripts/build_windows.bat`` 完成主程序构建与内容校验后调用。产物落在
``dist/windows/``：

* ``KaraokeStudio-windows.zip``（+ ``.sha256``）—— 唯一发布包。旧客户端没有
  schema-1 manifest 时直接走全量；新客户端由 v2 清单/delta 更新。
* ``release-tree/Lin-K Lyrics/`` —— 内部 canonical 树，不上传。app 文件来自
  PyInstaller 产物，runtime 文件也只在这一处物化一次。
* ``release-tree-files.json`` —— 内部 canonical 文件哈希索引，供
  ``build_delta.py`` 直接复用，不再二次扫描/哈希。

不再发布 ``KaraokeStudio-windows-app.zip`` / ``-runtime.zip`` /
``KaraokeStudio-windows.json``。旧客户端的 part 增量由此退役；首个 v2 版本
强制全量迁移，后续版本由统一文件树的 v2 delta 更新（runtime 与 app 文件不再
区分）。

runtime 复用/part 指纹的旧函数保留供历史构建与测试参考，但本入口不再生成或
发布 part 资产。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple


def _force_utf8_stdio() -> None:
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


_force_utf8_stdio()

ROOT = Path(__file__).resolve().parents[1]
DIST_ROOT = ROOT / "dist" / "windows"
APP_DIR_NAME = "Lin-K Lyrics"
APP_EXE_NAME = "Lin-K Lyrics.exe"
# 改名前的主程序 EXE 名。必须随包分发一份同内容副本：存量客户端的 Updater 用
# **旧 app 传入的** ``--app-exe`` 去校验更新包（apply_update 找不到就整包失败）
# 并在更新后按同一个名字重启。删掉它等于让所有旧版用户断更。
# 详见 docs/auto_update.md §8 发布不变量。
LEGACY_APP_EXE_NAME = "Karaoke Studio.exe"
# 第一个不再随包分发旧名主程序副本的版本：4.3.x 整条线（含 4.3.0.1 这类四段
# 补丁版）仍双名分发，自 4.4.0 起发布包只含新名 ``Lin-K Lyrics.exe``。改名迁移
# 机制自 4.2.8.9（2026-09-14）起持续为最新版，活跃安装已收敛到新名会话；仍以
# 旧名会话停留在 ≤4.2.8.8 的存量将无法自动更新，只能手动重下完整包——release
# body 头部的手动更新提示由 ``scripts/release.py`` 按同一版本追加。判定口径只有
# 这一处，``build_windows.bat`` 的复制步骤也通过 ``SHIP_LEGACY_APP_EXE`` 查询它。
FIRST_LEGACY_FREE_VERSION = (4, 4, 0)
UPDATER_EXE_NAME = "Updater.exe"
NATIVE_RENDERER_EXE_NAME = "krok_subtitle_renderer.exe"
# Skia sidecar（4.5.0 起随包、默认启用）与它运行时读取的 ICU 数据；两者都随源码
# 每版重编，属于 app part。
SKIA_RENDERER_EXE_NAME = "krok_skia_subtitle_renderer.exe"
SKIA_ICU_DATA_NAME = "icudtl.dat"
SKIA_PREVIEW_TARGET = "qml/Krok/SubtitleSkia"
# 根目录的 VC++ 运行时（app-local），让两个 sidecar 不加载用户系统里更旧的版本。
# 随构建机更新，属于 app part，复用旧 runtime zip 的版本里也会跟着更新。
ROOT_VC_RUNTIME_NAMES = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)
# 资产名刻意保持改名前的 "KaraokeStudio-" 前缀：存量 Updater 硬编码全量 zip 名，
# 且从 zip 名派生 manifest 名。改了会甩掉整个存量安装基数。
ASSET_BASE = "KaraokeStudio-windows"
MANIFEST_SCHEMA = 1
LOCAL_MANIFEST_FILENAME = ".installed_manifest.json"
LOCAL_MANIFEST_V2_FILENAME = ".installed_manifest_v2.json"
#: Canonical release tree and its hash index.  Every delivered artifact (app
#: part, runtime part, full zip, v2 manifest/delta) is derived from this one
#: tree so a file is materialised/generated exactly once per release.
RELEASE_TREE_DIRNAME = "release-tree"
RELEASE_FILES_INDEX = "release-tree-files.json"
# 发布端 runtime 收集策略版本。改变 PyInstaller 的模块/插件收集规则不一定会
# 改变包版本或 pip freeze；显式 profile 用来阻止错误复用缺少新组件的旧 runtime。
# Updater 不读取 build 字段，因此该值不影响存量客户端协议。
# v2: build_windows.bat 新增 Qt6\bin MSVC 运行时刷新（替换 14.26 旧 DLL），
#     必须阻止复用仍携带旧运行时的 v1 runtime zip。
# v3: 随包分发 aria2c（_internal/tools/aria2/），B 站下载走多连接。新增的是纯二进制，
#     既不改 pip freeze 也不改 dist-info，指纹会照旧匹配 —— 不撞 profile 的话 CI 会
#     原样复用上一版 runtime zip，aria2c 会被静默丢掉。
# v4: 主程序明确排除 torch；PyMSS 私有运行时在首次配置时单独安装 torch。禁止复用任何
#     可能由旧构建环境意外收集了 torch 的 runtime zip。
# v5: Bundle Deno and yt-dlp EJS scripts for YouTube JavaScript challenges.
# v6: Retain Qt GIF support and Pillow for animated line-band alpha effects.
# v7: Bundle Qt WebEngine and its dependencies for YouTube login.
# _internal 下不属于 runtime 的顶层条目（属于 app part 或本地状态）。
INTERNAL_NON_RUNTIME_NAMES = {
    "krok_helper",
    "strange_uta_game",
    LOCAL_MANIFEST_FILENAME,
}


def read_app_version() -> str:
    text = (ROOT / "krok_helper" / "config.py").read_text(encoding="utf-8")
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', text)
    if not m:
        raise SystemExit("无法从 krok_helper/config.py 解析 APP_VERSION")
    return m.group(1)


def _version_tuple(version: str) -> tuple[int, ...]:
    """KS 的四段版本比较语义：逐段比整数，``3.1.7.4`` 大于 ``3.1.7``。"""
    return tuple(int(part) for part in version.split("."))


def ship_legacy_app_exe(version: str | None = None) -> bool:
    """旧名副本是否随该版本分发：仅首个无旧名版本（4.4.0）之前分发，其后一律停发。"""
    if version is None:
        version = read_app_version()
    return _version_tuple(version) < FIRST_LEGACY_FREE_VERSION


#: 当前仓库版本（``krok_helper/config.py`` 的 ``APP_VERSION``）是否仍处迁移期。
#: bump 到首个无旧名版本（4.4.0）后自动翻转，APP_TARGETS / main() 护栏 / bat
#: 复制步骤共用。
SHIP_LEGACY_APP_EXE = ship_legacy_app_exe()

APP_TARGETS = [
    APP_EXE_NAME,
    # 兼容副本必须在 targets 里：增量更新的 orphan cleanup 会删掉「本地 manifest 有、
    # 新 manifest 没有」的文件，漏了它旧客户端更新完就重启不起来。
    *([LEGACY_APP_EXE_NAME] if SHIP_LEGACY_APP_EXE else []),
    UPDATER_EXE_NAME,
    NATIVE_RENDERER_EXE_NAME,
    SKIA_RENDERER_EXE_NAME,
    SKIA_ICU_DATA_NAME,
    SKIA_PREVIEW_TARGET,
    *ROOT_VC_RUNTIME_NAMES,
    "_internal/krok_helper",
    "_internal/strange_uta_game",
]

# ───────────────────────── 哈希 ─────────────────────────


def sha256_of_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(64 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def content_hash_of_zip(zip_path: Path) -> str:
    """zip 内容哈希（路径+内容，确定性），必须与 updater_app/main.py 完全一致。"""
    entries: List[Tuple[str, str]] = []
    with zipfile.ZipFile(str(zip_path), "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            content = zf.read(info.filename)
            entries.append((info.filename, hashlib.sha256(content).hexdigest()))
    entries.sort(key=lambda e: e[0])
    combined = "\n".join(f"{name}:{h}" for name, h in entries)
    return hashlib.sha256(combined.encode("ascii")).hexdigest().lower()


def write_sha256_sidecar(target: Path) -> Path:
    digest = sha256_of_file(target)
    sidecar = target.with_name(target.name + ".sha256")
    sidecar.write_text(f"{digest}  {target.name}\n", encoding="ascii")
    print(f"  + {sidecar.name}  (sha256={digest})")
    return sidecar


# ───────────────────────── 打包 ─────────────────────────


def compute_runtime_targets(app_dir: Path) -> List[str]:
    internal = app_dir / "_internal"
    if not internal.is_dir():
        raise SystemExit(f"找不到 {internal}")
    out: List[str] = []
    for child in sorted(internal.iterdir(), key=lambda p: p.name.lower()):
        if child.name in INTERNAL_NON_RUNTIME_NAMES:
            continue
        out.append(f"_internal/{child.name}")
    return out


def pack_full_zip(zip_path: Path, app_dir: Path) -> None:
    """全量 zip，保持既有布局：zip 内带 ``Karaoke Studio/`` 单一顶层目录。"""
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(str(zip_path), "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for f in sorted(app_dir.rglob("*")):
            if f.is_file():
                rel = f.relative_to(app_dir.parent)
                zf.write(f, arcname=str(rel).replace("\\", "/"))


# ───────────────────── 唯一发布树（canonical release tree） ─────────────────────
#
# 主程序构建目录（dist/windows/Lin-K Lyrics）是 PyInstaller 的原始产物；runtime
# 复用却来自上一版 runtime zip。过去 app part 从原目录打包、runtime part 复用旧
# zip、完整 zip 又从原目录重新打包，导致同一“逻辑文件”出现两份字节（完整 zip
# 的 runtime 与实际下发的 runtime part 不一致）。
#
# 现在先把最终要发布的内容物化成一棵 release-tree：app 文件来自本次构建，runtime
# 文件来自本次构建或复用的 runtime zip（二选一）。所有 part、完整 zip、v2 清单
# 与 delta 都从这棵树读取，保证每个文件只有一份 canonical 字节。


def _iter_tree_files(root: Path):
    """Yield every file/symlink below root without following symlinks."""
    stack = [root]
    while stack:
        current = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.is_symlink():
                    yield path
                elif entry.is_dir(follow_symlinks=False):
                    stack.append(path)
                elif entry.is_file(follow_symlinks=False):
                    yield path


def _files_under_targets(root: Path, targets: List[str]) -> List[str]:
    seen: set[str] = set()
    result: List[str] = []
    for target in targets:
        source = root / target
        if source.is_file() or source.is_symlink():
            candidates = [source]
        elif source.is_dir():
            candidates = list(_iter_tree_files(source))
        else:
            raise SystemExit(f"缺少必需 target：{source}")
        for path in candidates:
            rel = path.relative_to(root).as_posix()
            if rel not in seen:
                seen.add(rel)
                result.append(rel)
    return sorted(result)


def _copy_targets(source_root: Path, destination_root: Path, targets: List[str]) -> None:
    for target in targets:
        source = source_root / target
        if not source.exists() and not source.is_symlink():
            raise SystemExit(f"缺少必需 target：{source}")
        destination = destination_root / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            if destination.exists() or destination.is_symlink():
                destination.unlink()
            destination.symlink_to(os.readlink(source))
        elif source.is_dir():
            shutil.copytree(source, destination, dirs_exist_ok=True, symlinks=True)
        else:
            shutil.copy2(source, destination)


def _safe_zip_member(name: str) -> str:
    value = name.replace("\\", "/").lstrip("/")
    parts = [part for part in value.split("/") if part]
    if not parts or any(part in (".", "..") for part in parts):
        raise SystemExit(f"runtime zip 包含非法路径：{name!r}")
    return "/".join(parts)


def materialize_release_tree(
    app_dir: Path,
    release_parent: Path,
    *,
    app_targets: List[str],
    runtime_targets: List[str],
) -> Path:
    """Create the one canonical tree used by every release artifact."""
    tree = release_parent / APP_DIR_NAME
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True)

    _copy_targets(app_dir, tree, app_targets)
    _copy_targets(app_dir, tree, runtime_targets)
    return tree


def write_release_files_index(tree: Path, index_path: Path) -> Path:
    """Hash the canonical tree once and persist the result for build_delta."""
    entries: Dict[str, dict] = {}
    for path in _iter_tree_files(tree):
        rel = path.relative_to(tree).as_posix()
        if rel in (f"_internal/{LOCAL_MANIFEST_FILENAME}", f"_internal/{LOCAL_MANIFEST_V2_FILENAME}"):
            continue
        if path.is_symlink():
            target = os.readlink(path)
            digest = hashlib.sha256(target.encode("utf-8")).hexdigest()
            entries[rel] = {"sha256": digest, "size": len(target.encode("utf-8")), "symlink": target}
        else:
            digest = sha256_of_file(path)
            payload = {"sha256": digest, "size": path.stat().st_size}
            if os.name != "nt":
                payload["mode"] = stat.S_IMODE(path.stat().st_mode)
            entries[rel] = payload
    index_path.write_text(json.dumps(entries, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"  + {index_path.name}（{len(entries)} 个文件，canonical 哈希）")
    return index_path


def _zip_content_hash(zip_path: Path) -> str:
    entries: List[Tuple[str, str]] = []
    with zipfile.ZipFile(str(zip_path)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            entries.append((info.filename, hashlib.sha256(zf.read(info.filename)).hexdigest()))
    entries.sort(key=lambda item: item[0])
    combined = "\n".join(f"{name}:{digest}" for name, digest in entries)
    return hashlib.sha256(combined.encode("ascii")).hexdigest().lower()


def _tree_subset_hash(tree: Path, rel_paths: List[str]) -> str:
    entries = [(rel, sha256_of_file(tree / rel)) for rel in rel_paths]
    entries.sort(key=lambda item: item[0])
    combined = "\n".join(f"{name}:{digest}" for name, digest in entries)
    return hashlib.sha256(combined.encode("ascii")).hexdigest().lower()


def verify_release_artifacts(
    tree: Path,
    *,
    app_targets: List[str],
    runtime_targets: List[str],
    app_zip: Optional[Path],
    runtime_zip: Optional[Path],
    full_zip: Path,
) -> None:
    """Check every delivered artifact is a subset of the canonical tree."""
    app_files = _files_under_targets(tree, app_targets)
    runtime_files = _files_under_targets(tree, runtime_targets)
    app_set, runtime_set = set(app_files), set(runtime_files)
    if app_set & runtime_set:
        raise SystemExit(f"app/runtime part 文件重叠：{sorted(app_set & runtime_set)[:10]}")
    tree_files = {
        path.relative_to(tree).as_posix()
        for path in _iter_tree_files(tree)
        if path.relative_to(tree).as_posix()
        not in (f"_internal/{LOCAL_MANIFEST_FILENAME}", f"_internal/{LOCAL_MANIFEST_V2_FILENAME}")
    }
    if app_set | runtime_set != tree_files:
        raise SystemExit(
            "app/runtime targets 未覆盖 canonical tree："
            + "、".join(sorted(tree_files - app_set - runtime_set)[:10])
        )
    if app_zip is not None and _zip_content_hash(app_zip) != _tree_subset_hash(tree, app_files):
        raise SystemExit("app part zip 与 canonical tree 内容不一致")
    if runtime_zip is not None and _zip_content_hash(runtime_zip) != _tree_subset_hash(tree, runtime_files):
        raise SystemExit("runtime part zip 与 canonical tree 内容不一致")
    with zipfile.ZipFile(str(full_zip)) as archive:
        names = {info.filename for info in archive.infolist() if not info.is_dir()}
    expected = {
        f"{APP_DIR_NAME}/{path.relative_to(tree).as_posix()}"
        for path in _iter_tree_files(tree)
    }
    if names != expected:
        raise SystemExit("完整 zip 与 canonical tree 文件集合不一致")
    parts = f"app {len(app_files)} / runtime {len(runtime_files)} / " if app_zip else ""
    print(f"  ✓ canonical tree 校验：{parts}全量 {len(expected)}")


# ───────────────────────── runtime 复用 ─────────────────────────


def write_installed_manifest(app_dir: Path, version: str, parts: dict) -> Path:
    payload = {
        "version": version,
        "schema": MANIFEST_SCHEMA,
        "parts": {
            pid: {
                "sha256": info["sha256"],
                "asset": info["asset"],
                "targets": list(info["targets"]),
            }
            for pid, info in parts.items()
        },
        "installed_at": int(time.time()),
    }
    p = app_dir / "_internal" / LOCAL_MANIFEST_FILENAME
    p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"  + 出厂本地清单: {p.relative_to(app_dir.parent)}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--dist-root",
        type=Path,
        default=DIST_ROOT,
        help="构建产物根目录（默认 dist/windows）",
    )
    args = parser.parse_args(argv)

    dist_root: Path = args.dist_root
    app_dir = dist_root / APP_DIR_NAME
    if not (app_dir / APP_EXE_NAME).exists():
        raise SystemExit(f"找不到 {app_dir / APP_EXE_NAME}，请先运行 build_windows.bat")
    if SHIP_LEGACY_APP_EXE and not (app_dir / LEGACY_APP_EXE_NAME).exists():
        # 缺了它，存量客户端的更新会整包失败（apply_update 找不到 --app-exe）。
        raise SystemExit(
            f"找不到兼容副本 {app_dir / LEGACY_APP_EXE_NAME}。"
            "build_windows.bat 必须在改名后复制一份旧名 EXE，否则旧版用户无法自动更新。"
        )
    if not SHIP_LEGACY_APP_EXE and (app_dir / LEGACY_APP_EXE_NAME).exists():
        # 停发期全量 zip 打包整个 app 目录，旧名文件若混进来会与 manifest 口径分叉
        # （增量用户会在下次更新时被 orphan cleanup 删掉它，全量安装用户却留着）。
        raise SystemExit(
            f"{app_dir / LEGACY_APP_EXE_NAME} 不应存在：本版本起停发旧名副本，"
            "请确认 build_windows.bat 的版本闸判定与 dist 目录为干净重建。"
        )
    if not (app_dir / UPDATER_EXE_NAME).exists():
        raise SystemExit(f"找不到 {app_dir / UPDATER_EXE_NAME}")

    version = read_app_version()
    print(f"== 增量分包 v{version} ==")

    # 清理上次构建可能残留的出厂清单，确保 part zip 与内容哈希不受污染
    stale = app_dir / "_internal" / LOCAL_MANIFEST_FILENAME
    if stale.exists():
        stale.unlink()

    runtime_targets = compute_runtime_targets(app_dir)
    print("[1/4] 物化 canonical release tree...")
    release_tree = materialize_release_tree(
        app_dir,
        dist_root / RELEASE_TREE_DIRNAME,
        app_targets=APP_TARGETS,
        runtime_targets=runtime_targets,
    )
    print(f"  + canonical tree: {release_tree}")

    print("[2/4] 写出厂本地清单...")
    write_installed_manifest(release_tree, version, {})

    print("[3/4] 打包全量 zip（唯一发布包，内容来自 canonical tree）...")
    full_zip = dist_root / f"{ASSET_BASE}.zip"
    pack_full_zip(full_zip, release_tree)
    print(f"  + {full_zip.name}  ({full_zip.stat().st_size / 1024 / 1024:.1f} MB)")
    write_sha256_sidecar(full_zip)

    print("[4/4] 校验产物并写 canonical 文件索引...")
    verify_release_artifacts(
        release_tree,
        app_targets=APP_TARGETS,
        runtime_targets=runtime_targets,
        app_zip=None,
        runtime_zip=None,
        full_zip=full_zip,
    )
    write_release_files_index(release_tree, dist_root / RELEASE_FILES_INDEX)

    print()
    print("发布资产（全部上传到 GitHub Release；v2 清单/delta 由 build_delta 生成）：")
    for name in (f"{ASSET_BASE}.zip", f"{ASSET_BASE}.zip.sha256"):
        print(f"  - dist/windows/{name}")
    print(f"  - dist/windows/{RELEASE_TREE_DIRNAME}/（内部 canonical 树，不上传）")
    print(f"  - dist/windows/{RELEASE_FILES_INDEX}（供 build_delta 复用哈希，不上传）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
