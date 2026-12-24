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
# 已退役 Direct2D sidecar 的同名占位程序（Skia 构建产出，约 100 KB，启动即退出）。
# 退役前安装的 Updater 把它列为完整包必备文件，缺了会拒绝整包更新，所以继续随包
# 分发，直到某个最低支持版本再停发（版本届时再定，届时参照 FIRST_LEGACY_FREE_VERSION
# 加版本闸）。见 docs/auto_update.md §8.2。
NATIVE_RENDERER_EXE_NAME = "krok_subtitle_renderer.exe"
# Skia sidecar（4.5.0 起随包、默认启用）与它运行时读取的 ICU 数据；两者都随源码
# 每版重编，属于 app part。
SKIA_RENDERER_EXE_NAME = "krok_skia_subtitle_renderer.exe"
SKIA_ICU_DATA_NAME = "icudtl.dat"
SKIA_PREVIEW_TARGET = "_internal/krok_helper/qml/Krok/SubtitleSkia"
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
#: 平台键 -> (资产名前缀, 默认产物目录)。ARM64 是独立的包，与 x64 互不替换。
PLATFORMS = {
    "windows-x64": (ASSET_BASE, DIST_ROOT),
    "windows-arm64": (f"{ASSET_BASE}-arm64", ROOT / "dist" / "windows-arm64"),
}
MANIFEST_SCHEMA = 1
LOCAL_MANIFEST_FILENAME = ".installed_manifest.json"
LOCAL_MANIFEST_V2_FILENAME = ".installed_manifest_v2.json"
#: v1（4.4.0–4.5.4.1）→ v2 的引导资产。旧 Updater 的宿主在启动前会按
#: ``KaraokeStudio-windows.json`` 的 ``parts.app`` 下载「app 分包」，从中抽出
#: ``Updater.exe`` 覆盖本地、再启动它——但旧 Updater 自己的增量流程只接受
#: schema ≤ 2。把这里写成 3 就能让同一份清单「只给宿主做引导」：宿主不校验
#: schema，旧 Updater 读到则回退完整包，于是这份 app part 只承载 Updater.exe。
BOOTSTRAP_MANIFEST_SCHEMA = 3
UPDATER_PART_ASSET = f"{ASSET_BASE}-updater.zip"
BOOTSTRAP_MANIFEST_NAME = f"{ASSET_BASE}.json"
#: 4.5.6 是最后一个不带引导资产的版本；之后的发行包都产出它，也据此在
#: ``sync_cnb_draft.required_assets`` 里列为必需资产（用「严格大于」比较，
#: 于是 4.5.6.1 / 4.5.7 / 4.6.0 都覆盖，历史 tag 不受影响）。
UPDATER_BOOTSTRAP_AFTER = (4, 5, 6)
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


def verify_release_artifacts(tree: Path, full_zip: Path) -> None:
    """Check the single full zip contains exactly the canonical tree."""
    with zipfile.ZipFile(str(full_zip)) as archive:
        names = {info.filename for info in archive.infolist() if not info.is_dir()}
    expected = {
        f"{APP_DIR_NAME}/{path.relative_to(tree).as_posix()}"
        for path in _iter_tree_files(tree)
    }
    # 4.4.4 Updater copies _internal but skips all new root directories.
    for filename in ("qmldir", "subtitle_skia_preview.qmltypes", "subtitle_skia_preview.dll", "icudtl.dat"):
        module_file = f"{APP_DIR_NAME}/{SKIA_PREVIEW_TARGET}/{filename}"
        if module_file not in names:
            raise SystemExit(f"Windows ZIP lacks the legacy-updater-compatible preview file: {module_file}")
    if names != expected:
        raise SystemExit("完整 zip 与 canonical tree 文件集合不一致")
    print(f"  ✓ canonical tree 校验：全量 {len(expected)}")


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


def write_updater_bootstrap(dist_root: Path, tree: Path, version: str) -> Tuple[Path, Path]:
    """生成 v1→v2 引导资产：只含 ``Updater.exe`` 的 app part 与其旧格式清单。

    ``KaraokeStudio-windows.zip`` 的名字由存量客户端硬编码派生 manifest 名，
    所以清单必须叫 ``KaraokeStudio-windows.json``；schema 用
    ``BOOTSTRAP_MANIFEST_SCHEMA`` 把「只给宿主引导」和「旧 Updater 的增量清单」
    区分开（见常量注释）。
    """

    updater = tree / UPDATER_EXE_NAME
    if not updater.is_file():
        raise SystemExit(f"找不到 {updater}")

    part = dist_root / UPDATER_PART_ASSET
    if part.exists():
        part.unlink()
    with zipfile.ZipFile(str(part), "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.write(updater, arcname=UPDATER_EXE_NAME)

    manifest = {
        "schema": BOOTSTRAP_MANIFEST_SCHEMA,
        "version": version,
        "parts": {
            "app": {
                "asset": part.name,
                "sha256": content_hash_of_zip(part),
                "size": part.stat().st_size,
                "targets": [UPDATER_EXE_NAME],
            }
        },
    }
    path = dist_root / BOOTSTRAP_MANIFEST_NAME
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"  + {part.name}  ({part.stat().st_size / 1024 / 1024:.2f} MB)")
    print(f"  + {path.name}")
    return path, part


def verify_updater_bootstrap(dist_root: Path, version: str) -> None:
    """自检引导资产：zip 只含 Updater.exe，清单的内容哈希/大小/版本一致。"""

    part = dist_root / UPDATER_PART_ASSET
    manifest_path = dist_root / BOOTSTRAP_MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != BOOTSTRAP_MANIFEST_SCHEMA:
        raise SystemExit("引导清单 schema 不符")
    if manifest.get("version") != version:
        raise SystemExit("引导清单 version 与当前版本不符")
    parts = manifest.get("parts")
    if not isinstance(parts, dict) or set(parts) != {"app"}:
        raise SystemExit("引导清单必须且只能包含 app 分包")
    app_part = parts["app"]
    if app_part.get("asset") != UPDATER_PART_ASSET:
        raise SystemExit("引导清单的 app 分包名不符")
    if app_part.get("size") != part.stat().st_size:
        raise SystemExit("引导清单的 app 分包大小不符")
    if app_part.get("sha256") != content_hash_of_zip(part):
        raise SystemExit("引导清单的 app 分包内容哈希不符")
    if app_part.get("targets") != [UPDATER_EXE_NAME]:
        raise SystemExit("引导分包 targets 必须只有 Updater.exe")
    with zipfile.ZipFile(str(part)) as archive:
        names = [info.filename for info in archive.infolist() if not info.is_dir()]
    if names != [UPDATER_EXE_NAME]:
        raise SystemExit(f"引导分包必须只含 {UPDATER_EXE_NAME}：{names}")
    print("  ✓ 引导资产自检通过")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--platform", choices=sorted(PLATFORMS), default="windows-x64")
    parser.add_argument(
        "--dist-root",
        type=Path,
        default=None,
        help="构建产物根目录（默认 dist/windows，ARM64 为 dist/windows-arm64）",
    )
    args = parser.parse_args(argv)

    asset_base, default_dist_root = PLATFORMS[args.platform]
    # v1 更新器从未有过 ARM64 版，引导资产只随 x64 包发布。
    ship_bootstrap = asset_base == ASSET_BASE
    dist_root: Path = args.dist_root or default_dist_root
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
    # vcruntime140_1.dll 只有 x64 版，ARM64 程序不会导入它，包里没有。
    app_targets = [name for name in APP_TARGETS
                   if args.platform != "windows-arm64" or name != "vcruntime140_1.dll"]
    print("[1/5] 物化 canonical release tree...")
    release_tree = materialize_release_tree(
        app_dir,
        dist_root / RELEASE_TREE_DIRNAME,
        app_targets=app_targets,
        runtime_targets=runtime_targets,
    )
    print(f"  + canonical tree: {release_tree}")

    print("[2/5] 写出厂本地清单...")
    write_installed_manifest(release_tree, version, {})

    print("[3/5] 打包全量 zip（唯一发布包，内容来自 canonical tree）...")
    full_zip = dist_root / f"{asset_base}.zip"
    pack_full_zip(full_zip, release_tree)
    print(f"  + {full_zip.name}  ({full_zip.stat().st_size / 1024 / 1024:.1f} MB)")
    write_sha256_sidecar(full_zip)

    if ship_bootstrap:
        print("[4/5] 生成 v1→v2 Updater 引导资产（updater-only app part）...")
        write_updater_bootstrap(dist_root, release_tree, version)
        verify_updater_bootstrap(dist_root, version)
    else:
        print("[4/5] 该平台没有 v1 更新器，跳过引导资产。")

    print("[5/5] 校验产物并写 canonical 文件索引...")
    verify_release_artifacts(release_tree, full_zip)
    write_release_files_index(release_tree, dist_root / RELEASE_FILES_INDEX)

    print()
    print("发布资产（全部上传到 GitHub Release；v2 清单/delta 由 build_delta 生成）：")
    for name in (
        f"{asset_base}.zip",
        f"{asset_base}.zip.sha256",
        *((BOOTSTRAP_MANIFEST_NAME, UPDATER_PART_ASSET) if ship_bootstrap else ()),
    ):
        print(f"  - {dist_root / name}")
    print(f"  - {dist_root / RELEASE_TREE_DIRNAME}（内部 canonical 树，不上传）")
    print(f"  - {dist_root / RELEASE_FILES_INDEX}（供 build_delta 复用哈希，不上传）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
