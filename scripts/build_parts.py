"""增量更新分包：app / runtime part zip + manifest + 全量 zip（Windows）。

在 ``scripts/build_windows.bat`` 完成主程序构建与内容校验后调用。产物全部落在
``dist/windows/``：

* ``KaraokeStudio-windows-app.zip``（+ ``.sha256``）——
  EXE + Updater.exe + GPU sidecar + ``_internal/krok_helper`` +
  ``_internal/strange_uta_game``，
  每次发版都变化，日常 bugfix 用户只需下载这个（约 65 MB）。
* ``KaraokeStudio-windows-runtime.zip``（+ ``.sha256``）——
  ``_internal/`` 其余全部内容（约 150 MB），依赖不变时跨版本复用同一份 zip，
  保证内容哈希稳定、老用户不重复下载。
* ``KaraokeStudio-windows.json`` —— 对外发布的增量清单（schema=1）。
  文件名必须是这个：存量客户端的 Updater 用
  ``asset_name.replace("StrangeUtaGame","manifest",1).replace(".zip",".json")``
  派生 manifest 名，对 ``KaraokeStudio-windows.zip`` 的派生结果就是它。
* ``KaraokeStudio-windows.zip``（+ ``.sha256``）—— 全量包（含出厂
  ``_internal/.installed_manifest.json``），旧客户端全量兜底路径继续使用。

runtime 复用（跨 CI 构建的确定性）：
    PyInstaller 重打包会引入字节级差异（pyc 时间戳等），干净环境重打 runtime
    必然算出新哈希，令所有老用户被迫重下 150 MB。因此依赖未变时必须复用上一版
    release 的 runtime zip 原文件。状态不走 git 缓存，而是随 release 资产走：
    manifest 里额外记录 ``build.dist_packages``（_internal 里的 .dist-info 扫描）
    与 ``build.freeze_hash``（构建环境 pip freeze 过滤后哈希），CI 在构建前把
    上一版的 manifest 与 runtime zip 下载到 ``dist/windows/prev/``，本脚本比对
    两个指纹，全部一致才复用。（Updater 只读 schema/parts/full，额外字段无害。）

canonical release tree（同一文件只生成一次）：
    本脚本先把最终内容物化到 ``dist/windows/release-tree/Lin-K Lyrics``。app 文件
    来自本次 PyInstaller 目录；runtime 文件来自复用的 runtime zip 或本次构建
    （二选一）。app part、runtime part、完整 zip、v2 清单的哈希都从这棵树/索引
    读取，完整 zip 与 runtime part 不再各自重打包一份 runtime 字节。索引
    ``release-tree-files.json`` 供 ``build_delta.py`` 直接复用，避免二次哈希。

与 ``updater_app/main.py``（SUG，随包分发给所有存量客户端）的契约：
    manifest schema=1；``parts.<id> = {asset, sha256, size, targets}``；
    part 的 ``sha256`` 是 **zip 内容哈希**（路径+内容，见 _content_hash_of_zip），
    不是 zip 文件本身的 sha256；``targets`` 是相对 app 根目录的路径列表；
    ``.sha256`` 旁车文件才是 zip 原文件哈希（coreutils 格式）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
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
RUNTIME_PROFILE = "youtube-webengine-v7"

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

# pip freeze 指纹的排除清单：仅排除确定不进包的构建工具。
# 宁可少排（多触发一次 runtime 重打）也不多排（漏掉真实依赖变化）。
FREEZE_EXCLUDES = {
    "pip",
    "setuptools",
    "wheel",
    "pyinstaller",
    "pyinstaller-hooks-contrib",
    "altgraph",
    "pefile",
    # Updater v2 build-only dependency: installed on the build machine so the
    # standalone Updater can bundle it, never present in the app runtime.
    "hdiffpatch",
    "attrs",
}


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


# ───────────────────────── 构建指纹 ─────────────────────────


def scan_dist_packages(app_dir: Path) -> Dict[str, str]:
    """扫描 ``_internal/*.dist-info``，返回 ``{规范名: 版本}``。"""
    internal = app_dir / "_internal"
    result: Dict[str, str] = {}
    if not internal.is_dir():
        return result
    for dist_info in sorted(internal.glob("*.dist-info")):
        metadata = dist_info / "METADATA"
        if not metadata.exists():
            metadata = dist_info / "PKG-INFO"
        if not metadata.exists():
            continue
        name = version = ""
        try:
            for line in metadata.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Name:"):
                    name = line.split(":", 1)[1].strip().lower().replace("_", "-")
                elif line.startswith("Version:"):
                    version = line.split(":", 1)[1].strip()
                if name and version:
                    break
        except OSError:
            continue
        if name and version:
            result[name] = version
    return result


def freeze_fingerprint() -> Tuple[str, List[str]]:
    """构建环境 ``pip freeze`` 过滤后的行 + 哈希。

    KS 的构建依赖不锁版本（bat 里 ensure_pkg 装 pip 当时解析的版本），dist-info
    扫描只覆盖随包携带元数据的包；freeze 指纹补上其余依赖的版本漂移检测。
    """
    try:
        output = subprocess.run(
            [sys.executable, "-m", "pip", "freeze"],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        ).stdout
    except Exception as exc:  # noqa: BLE001
        print(f"  ! pip freeze 失败（freeze 指纹置空，将总是重打 runtime）: {exc}")
        return "", []
    lines: List[str] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-e "):
            continue
        pkg = line.split("==")[0].split(" @ ")[0].strip().lower().replace("_", "-")
        if pkg in FREEZE_EXCLUDES:
            continue
        lines.append(line)
    lines.sort()
    digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest().lower()
    return digest, lines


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


def pack_part_zip(zip_path: Path, app_dir: Path, targets: List[str]) -> None:
    """把 app 根目录下 targets 列出的内容打成一个 zip（arcname = 相对 app 根路径）。"""
    missing = [target for target in targets if not (app_dir / target).exists()]
    if missing:
        raise SystemExit(
            "app part 缺少必需 target：" + "、".join(missing)
        )
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(str(zip_path), "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for target in targets:
            src = app_dir / target
            if src.is_file():
                zf.write(src, arcname=target)
            else:
                for f in sorted(src.rglob("*")):
                    if f.is_file():
                        rel = f.relative_to(app_dir)
                        zf.write(f, arcname=str(rel).replace("\\", "/"))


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
    runtime_source_zip: Optional[Path],
) -> Path:
    """Create the one canonical tree used by every release artifact."""
    tree = release_parent / APP_DIR_NAME
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True)

    _copy_targets(app_dir, tree, app_targets)
    if runtime_source_zip is not None:
        # Reused runtime zip is the canonical runtime.  New runtime files from
        # this build would mean the reuse fingerprint is stale; fail loudly
        # instead of producing a full zip that differs from the part.
        app_runtime = set(_files_under_targets(app_dir, runtime_targets))
        source_files: set[str] = set()
        with zipfile.ZipFile(str(runtime_source_zip)) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                rel = _safe_zip_member(info.filename)
                source_files.add(rel)
                destination = tree / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, open(destination, "wb") as output:
                    shutil.copyfileobj(source, output)
                mode = info.external_attr >> 16
                if mode and os.name != "nt":
                    os.chmod(destination, stat.S_IMODE(mode))
        extra = sorted(app_runtime - source_files)
        if extra:
            raise SystemExit(
                "复用 runtime zip 与本次构建的 runtime 文件集合不一致：\n  "
                + "\n  ".join(extra[:20])
                + "\n请 bump RUNTIME_PROFILE 或修正复用指纹后重新打包 runtime。"
            )
    else:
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
    app_zip: Path,
    runtime_zip: Path,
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
    if _zip_content_hash(app_zip) != _tree_subset_hash(tree, app_files):
        raise SystemExit("app part zip 与 canonical tree 内容不一致")
    if _zip_content_hash(runtime_zip) != _tree_subset_hash(tree, runtime_files):
        raise SystemExit("runtime part zip 与 canonical tree 内容不一致")
    with zipfile.ZipFile(str(full_zip)) as archive:
        names = {info.filename for info in archive.infolist() if not info.is_dir()}
    expected = {
        f"{APP_DIR_NAME}/{path.relative_to(tree).as_posix()}"
        for path in _iter_tree_files(tree)
    }
    if names != expected:
        raise SystemExit("完整 zip 与 canonical tree 文件集合不一致")
    print(f"  ✓ canonical tree 校验：app {len(app_files)} / runtime {len(runtime_files)} / 全量 {len(expected)}")


# ───────────────────────── runtime 复用 ─────────────────────────


def load_prev_manifest(prev_dir: Path) -> Optional[dict]:
    p = prev_dir / f"{ASSET_BASE}.json"
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"  ! 上一版 manifest 解析失败（忽略复用）: {exc}")
        return None
    return data if isinstance(data, dict) else None


def try_reuse_runtime(
    prev_dir: Path,
    runtime_zip: Path,
    dist_packages: Dict[str, str],
    freeze_hash: str,
    require_reuse: bool,
) -> Optional[str]:
    """依赖指纹一致时复用上一版 runtime zip。

    成功返回其内容哈希（直接取上一版 manifest 记录，避免重算 150 MB zip），
    不能复用返回 ``None``。
    """
    prev_manifest = load_prev_manifest(prev_dir)
    if prev_manifest is None:
        print("  未找到上一版 manifest（首次分包发布），重新打包 runtime")
        return None

    prev_build = prev_manifest.get("build") or {}
    prev_pkgs = prev_build.get("dist_packages") or {}
    prev_freeze = prev_build.get("freeze_hash") or ""
    prev_profile = prev_build.get("runtime_profile") or ""
    prev_runtime = (prev_manifest.get("parts") or {}).get("runtime") or {}
    prev_sha = prev_runtime.get("sha256") or ""

    if not prev_pkgs or not prev_sha:
        print("  上一版 manifest 缺少构建指纹或 runtime sha256，重新打包 runtime")
        return None
    if prev_profile != RUNTIME_PROFILE:
        print(
            "  runtime 收集策略已变化"
            f"（{prev_profile or '旧版未记录'} -> {RUNTIME_PROFILE}），重新打包 runtime"
        )
        return None
    if prev_pkgs != dist_packages:
        added = sorted(set(dist_packages) - set(prev_pkgs))
        removed = sorted(set(prev_pkgs) - set(dist_packages))
        changed = sorted(
            k for k in set(prev_pkgs) & set(dist_packages) if prev_pkgs[k] != dist_packages[k]
        )
        print("  dist-info 包版本已变化，重新打包 runtime")
        for label, names in (("新增", added), ("移除", removed), ("变更", changed)):
            if names:
                print(f"    {label}: {', '.join(names)}")
        return None
    if not freeze_hash or not prev_freeze or prev_freeze != freeze_hash:
        print("  构建环境 pip freeze 指纹不一致（或缺失），重新打包 runtime")
        return None

    prev_zip = prev_dir / f"{ASSET_BASE}-runtime.zip"
    if not prev_zip.exists():
        message = (
            "依赖指纹与上一版完全一致，本应复用上一版 runtime zip，"
            f"但 {prev_zip} 不存在。CI 应在构建前把上一版 runtime zip 下载到该位置；"
            "重打 runtime 会改变内容哈希，令所有老用户被迫重下 runtime。"
        )
        if require_reuse:
            raise SystemExit(f"x --require-runtime-reuse: {message}")
        print(f"  ! {message}")
        return None

    print("  校验上一版 runtime zip 内容哈希...")
    actual = content_hash_of_zip(prev_zip)
    if actual != prev_sha.lower():
        message = f"上一版 runtime zip 内容哈希不匹配（期望 {prev_sha[:12]}…，实际 {actual[:12]}…）"
        if require_reuse:
            raise SystemExit(f"x --require-runtime-reuse: {message}")
        print(f"  ! {message}，重新打包 runtime")
        return None

    if runtime_zip.exists():
        runtime_zip.unlink()
    import shutil

    shutil.copy2(str(prev_zip), str(runtime_zip))
    print(f"  = 复用上一版 runtime zip → {runtime_zip.name}（用户不会重新下载）")
    return actual


# ───────────────────────── 清单 ─────────────────────────


def part_payload(zip_path: Path, targets: List[str], content_hash: str) -> dict:
    return {
        "asset": zip_path.name,
        "sha256": content_hash,
        "size": zip_path.stat().st_size,
        "targets": list(targets),
    }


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


def write_release_manifest(
    out_dir: Path,
    version: str,
    parts: dict,
    full_zip: Path,
    dist_packages: Dict[str, str],
    freeze_hash: str,
) -> Path:
    manifest = {
        "version": version,
        "schema": MANIFEST_SCHEMA,
        "parts": parts,
        "full": {
            "asset": full_zip.name,
            "sha256": content_hash_of_zip(full_zip),
            "size": full_zip.stat().st_size,
        },
        # Updater 只读 schema/parts/full；build 是发布端自用的复用指纹。
        "build": {
            "dist_packages": dist_packages,
            "freeze_hash": freeze_hash,
            "runtime_profile": RUNTIME_PROFILE,
        },
    }
    p = out_dir / f"{ASSET_BASE}.json"
    p.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"  + {p.name}")
    return p


# ───────────────────────── 主流程 ─────────────────────────


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--dist-root",
        type=Path,
        default=DIST_ROOT,
        help="构建产物根目录（默认 dist/windows）",
    )
    parser.add_argument(
        "--prev-dir",
        type=Path,
        default=None,
        help="上一版 release 资产目录（manifest + runtime zip，默认 <dist-root>/prev）",
    )
    parser.add_argument(
        "--require-runtime-reuse",
        action="store_true",
        help="依赖未变却无法复用上一版 runtime zip 时报错退出（CI 安全闸）",
    )
    args = parser.parse_args(argv)

    dist_root: Path = args.dist_root
    prev_dir: Path = args.prev_dir or (dist_root / "prev")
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
    print("[1/6] 准备 runtime 与 canonical release tree...")
    dist_packages = scan_dist_packages(app_dir)
    freeze_hash, _freeze_lines = freeze_fingerprint()
    print(f"  dist-info: {len(dist_packages)} 个包; freeze 指纹: {freeze_hash[:12] or '（空）'}…")
    runtime_zip = dist_root / f"{ASSET_BASE}-runtime.zip"
    runtime_hash = try_reuse_runtime(
        prev_dir, runtime_zip, dist_packages, freeze_hash, args.require_runtime_reuse
    )
    reused_runtime = runtime_hash is not None
    release_tree = materialize_release_tree(
        app_dir,
        dist_root / RELEASE_TREE_DIRNAME,
        app_targets=APP_TARGETS,
        runtime_targets=runtime_targets,
        runtime_source_zip=runtime_zip if reused_runtime else None,
    )
    print(f"  + canonical tree: {release_tree}")

    print(f"[2/6] 打包 app part（{len(APP_TARGETS)} targets）...")
    app_zip = dist_root / f"{ASSET_BASE}-app.zip"
    pack_part_zip(app_zip, release_tree, APP_TARGETS)
    app_hash = content_hash_of_zip(app_zip)
    print(f"  + {app_zip.name}  ({app_zip.stat().st_size / 1024 / 1024:.1f} MB)")
    write_sha256_sidecar(app_zip)

    print(f"[3/6] 打包 runtime part（{len(runtime_targets)} targets）...")
    if not reused_runtime:
        pack_part_zip(runtime_zip, release_tree, runtime_targets)
        runtime_hash = content_hash_of_zip(runtime_zip)
    print(f"  + {runtime_zip.name}  ({runtime_zip.stat().st_size / 1024 / 1024:.1f} MB)")
    write_sha256_sidecar(runtime_zip)

    parts = {
        "app": part_payload(app_zip, APP_TARGETS, app_hash),
        "runtime": part_payload(runtime_zip, runtime_targets, runtime_hash),
    }

    print("[4/6] 写出厂本地清单到 canonical tree...")
    write_installed_manifest(release_tree, version, parts)

    print("[5/6] 打包全量 zip（含出厂清单，内容来自同一棵 canonical tree）...")
    full_zip = dist_root / f"{ASSET_BASE}.zip"
    pack_full_zip(full_zip, release_tree)
    print(f"  + {full_zip.name}  ({full_zip.stat().st_size / 1024 / 1024:.1f} MB)")
    write_sha256_sidecar(full_zip)

    print("[6/6] 校验产物并写 canonical 文件索引 / 发布 manifest...")
    verify_release_artifacts(
        release_tree,
        app_targets=APP_TARGETS,
        runtime_targets=runtime_targets,
        app_zip=app_zip,
        runtime_zip=runtime_zip,
        full_zip=full_zip,
    )
    write_release_files_index(release_tree, dist_root / RELEASE_FILES_INDEX)
    write_release_manifest(dist_root, version, parts, full_zip, dist_packages, freeze_hash)

    print()
    print("发布资产（全部上传到 GitHub Release）：")
    for name in (
        f"{ASSET_BASE}.zip",
        f"{ASSET_BASE}.zip.sha256",
        f"{ASSET_BASE}.json",
        f"{ASSET_BASE}-app.zip",
        f"{ASSET_BASE}-app.zip.sha256",
        f"{ASSET_BASE}-runtime.zip",
        f"{ASSET_BASE}-runtime.zip.sha256",
    ):
        print(f"  - dist/windows/{name}")
    print(f"  - dist/windows/{RELEASE_TREE_DIRNAME}/（内部 canonical 树，不上传）")
    print(f"  - dist/windows/{RELEASE_FILES_INDEX}（供 build_delta 复用哈希，不上传）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
