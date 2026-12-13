"""Apply HDiffPatch delta packs to a staging tree.

A delta pack is a ZIP containing ``index.json`` plus one patch entry per
changed file.  Applying a chain never touches the installation directory: each
hop reads the previous content from the staging tree when an earlier hop
already materialised the file, otherwise from the local installation.  The
result is a sparse staging tree containing only files changed anywhere in the
chain.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import time
import zipfile
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from krok_helper.messages import SourceMessage

from .hashing import file_mode, link_target, sha256_bytes, sha256_file, sha256_path, tree_paths
from .manifest import ManifestError, safe_relative_path, version_key

DELTA_SCHEMA = 1
SUPPORTED_FORMAT = "hdiffpatch"
SUPPORTED_COMPRESSION = "zstd"
VERIFY_WORKERS = 4
VERIFY_PROGRESS = "[v2] 校验文件：%3d%%（%d/%d）"

_HDIFF_IMPORT_ERROR = (
    "Updater 缺少 HDiffPatch 运行库（hdiffpatch）。"
    "请重新下载完整安装包，或检查更新器打包是否收集了 hdiffpatch。"
)


class DeltaError(ManifestError):
    """The delta pack is invalid or cannot be applied."""


@dataclass(frozen=True)
class PatchEntry:
    path: str
    old_sha256: str | None
    new_sha256: str
    new_size: int
    mode: int | None
    symlink: str | None
    patch: str | None
    patch_sha256: str | None
    data: str | None
    data_sha256: str | None


@dataclass(frozen=True)
class DeltaPack:
    from_version: str
    to_version: str
    format: str
    compression: str
    files: tuple[PatchEntry, ...]
    removed: tuple[str, ...]


@dataclass
class StageResult:
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    new_sizes: int = 0


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise DeltaError(message)


def _sha(value: object, what: str) -> str:
    _require(isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value.lower()),
             f"{what}不是 sha256")
    return str(value).lower()


def _size(value: object, what: str) -> int:
    _require(type(value) is int and value >= 0, f"{what}必须是非负整数")
    return int(value)


def parse_index(raw: bytes) -> DeltaPack:
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise DeltaError("差分包 index.json 不是合法 JSON") from exc
    _require(isinstance(payload, dict), "差分包索引必须是对象")
    _require(payload.get("schema") == DELTA_SCHEMA, "差分包 schema 不支持")
    from_version = payload.get("from_version")
    to_version = payload.get("to_version")
    _require(isinstance(from_version, str) and isinstance(to_version, str), "差分包版本无效")
    version_key(from_version)
    version_key(to_version)
    fmt = payload.get("format")
    _require(fmt == SUPPORTED_FORMAT, f"不支持的差分格式：{fmt!r}")
    compression = payload.get("compression")
    _require(compression in (None, SUPPORTED_COMPRESSION), f"不支持的差分压缩：{compression!r}")
    raw_files = payload.get("files")
    _require(isinstance(raw_files, list), "差分包 files 必须是数组")
    files: list[PatchEntry] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_files):
        _require(isinstance(item, dict), f"files[{index}] 必须是对象")
        try:
            path = safe_relative_path(item.get("path"))
        except ManifestError as exc:
            raise DeltaError(str(exc)) from exc
        _require(path not in seen, f"差分包文件重复：{path}")
        seen.add(path)
        old_sha = item.get("old_sha256")
        old_sha = _sha(old_sha, f"{path}.old_sha256") if old_sha else None
        new_sha = _sha(item.get("new_sha256"), f"{path}.new_sha256")
        new_size = _size(item.get("new_size"), f"{path}.new_size")
        mode = item.get("mode")
        if mode is not None:
            _require(type(mode) is int and 0 <= mode <= 0o7777, f"{path}.mode 无效")
        symlink = item.get("symlink")
        if symlink is not None:
            _require(isinstance(symlink, str) and bool(symlink) and "\x00" not in symlink,
                     f"{path}.symlink 无效")
        patch = item.get("patch")
        patch_sha = item.get("patch_sha256")
        data = item.get("data")
        data_sha = item.get("data_sha256")
        if patch is not None:
            try:
                safe_relative_path(patch)
            except ManifestError as exc:
                raise DeltaError(str(exc)) from exc
            patch_sha = _sha(patch_sha, f"{path}.patch_sha256")
        if data is not None:
            try:
                safe_relative_path(data)
            except ManifestError as exc:
                raise DeltaError(str(exc)) from exc
            data_sha = _sha(data_sha, f"{path}.data_sha256")
        _require(
            symlink is not None or patch is not None or data is not None,
            f"{path} 缺少补丁或数据",
        )
        files.append(PatchEntry(path, old_sha, new_sha, new_size, mode, symlink, patch, patch_sha, data, data_sha))
    removed_raw = payload.get("removed") or []
    _require(isinstance(removed_raw, list), "差分包 removed 必须是数组")
    removed: list[str] = []
    for value in removed_raw:
        try:
            rel = safe_relative_path(value)
        except ManifestError as exc:
            raise DeltaError(str(exc)) from exc
        _require(rel not in seen, f"文件同时出现在 files 和 removed：{rel}")
        removed.append(rel)
    return DeltaPack(from_version, to_version, str(fmt), str(compression or SUPPORTED_COMPRESSION),
                     tuple(files), tuple(removed))


def read_delta_pack(zip_path: Path) -> tuple[DeltaPack, zipfile.ZipFile]:
    archive = zipfile.ZipFile(str(zip_path))
    try:
        index = parse_index(archive.read("index.json"))
    except KeyError as exc:
        archive.close()
        raise DeltaError("差分包缺少 index.json") from exc
    except Exception:
        archive.close()
        raise
    return index, archive


def _read_archive_member(archive: zipfile.ZipFile, name: str, expected: str) -> bytes:
    try:
        data = archive.read(name)
    except KeyError as exc:
        raise DeltaError(f"差分包缺少文件：{name}") from exc
    except (OSError, zipfile.BadZipFile) as exc:
        raise DeltaError(f"差分包读取失败：{name}（{exc}）") from exc
    if sha256_bytes(data) != expected:
        raise DeltaError(f"差分包成员哈希不匹配：{name}")
    return data


def _hdiffpatch():
    try:
        import hdiffpatch  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - exercised by packaging checks
        raise DeltaError(_HDIFF_IMPORT_ERROR) from exc
    return hdiffpatch


def _write_staged_file(stage_dir: Path, path: str, data: bytes, mode: int | None) -> None:
    dest = stage_dir / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink() or dest.exists():
        if dest.is_dir() and not dest.is_symlink():
            shutil.rmtree(str(dest))
        else:
            dest.unlink()
    dest.write_bytes(data)
    if mode is not None and os.name != "nt":
        os.chmod(dest, stat.S_IMODE(mode))


def _write_staged_symlink(stage_dir: Path, path: str, target: str) -> None:
    dest = stage_dir / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink() or dest.exists():
        if dest.is_dir() and not dest.is_symlink():
            shutil.rmtree(str(dest))
        else:
            dest.unlink()
    os.symlink(target, dest)


def _stage_path(stage_dir: Path, path: str) -> Path | None:
    candidate = stage_dir / path
    return candidate if candidate.is_symlink() or candidate.exists() else None


def _verify_old(path: Path, expected: str | None) -> None:
    if expected is None:
        # A path may be removed in one hop and re-added later; the signed
        # manifest already authorises replacing whatever is there.
        return
    if not (path.exists() or path.is_symlink()):
        raise DeltaError(f"本地缺少差分包依赖的文件：{path.name}")
    actual, _size, _target = sha256_path(path)
    if actual != expected:
        raise DeltaError(f"本地文件哈希与差分包不符：{path.name}")


def apply_delta_pack(
    pack: DeltaPack,
    archive: zipfile.ZipFile,
    *,
    old_root: Path,
    stage_dir: Path,
    expected_from: str,
    expected_to: str,
    log=None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> StageResult:
    """Apply one hop to ``stage_dir``, returning changed/removed paths.

    ``progress_cb(done, total)`` is called after each file entry is staged.
    """
    if pack.from_version != expected_from or pack.to_version != expected_to:
        raise DeltaError(
            f"差分包版本不匹配：{pack.from_version}->{pack.to_version}，"
            f"期望 {expected_from}->{expected_to}"
        )
    result = StageResult()
    hdiff = None
    for entry in pack.files:
        staged = _stage_path(stage_dir, entry.path)
        old_path = staged if staged is not None else (old_root / entry.path)
        _verify_old(old_path, entry.old_sha256)
        if entry.symlink is not None:
            if os.name == "nt":
                raise DeltaError("Windows 更新包不能包含符号链接")
            _write_staged_symlink(stage_dir, entry.path, entry.symlink)
            actual, _size, _target = sha256_path(stage_dir / entry.path)
            if actual != entry.new_sha256:
                raise DeltaError(f"符号链接目标哈希不匹配：{entry.path}")
        elif entry.data is not None:
            data = _read_archive_member(archive, entry.data, entry.data_sha256 or "")
            if len(data) != entry.new_size or sha256_bytes(data) != entry.new_sha256:
                raise DeltaError(f"新文件内容哈希不匹配：{entry.path}")
            _write_staged_file(stage_dir, entry.path, data, entry.mode)
        else:
            if hdiff is None:
                hdiff = _hdiffpatch()
            if old_path.is_symlink() or not old_path.is_file():
                raise DeltaError(f"差分目标不是普通文件：{entry.path}")
            old_data = old_path.read_bytes()
            patch = _read_archive_member(archive, entry.patch or "", entry.patch_sha256 or "")
            try:
                new_data = hdiff.apply(old_data, patch)
            except Exception as exc:  # noqa: BLE001 - third-party extension
                raise DeltaError(f"HDiffPatch 应用失败：{entry.path}（{exc}）") from exc
            if len(new_data) != entry.new_size or sha256_bytes(new_data) != entry.new_sha256:
                raise DeltaError(f"补丁结果哈希不匹配：{entry.path}")
            _write_staged_file(stage_dir, entry.path, new_data, entry.mode or file_mode(old_path))
        result.changed.append(entry.path)
        result.new_sizes += entry.new_size
        if log is not None:
            log.info("[v2] 已应用 %s（%d 字节）", entry.path, entry.new_size)
        if progress_cb is not None:
            progress_cb(len(result.changed), len(pack.files))
    for rel in pack.removed:
        staged = _stage_path(stage_dir, rel)
        if staged is not None:
            if staged.is_dir() and not staged.is_symlink():
                shutil.rmtree(str(staged))
            else:
                staged.unlink()
        result.removed.append(rel)
    return result


def find_entry(pack: DeltaPack, path: str) -> PatchEntry | None:
    """Return the entry for ``path`` (``None`` when the hop did not change it)."""
    for entry in pack.files:
        if entry.path == path:
            return entry
    return None


def apply_entry_bytes(archive: zipfile.ZipFile, entry: PatchEntry, old_bytes: bytes) -> bytes:
    """Materialise one entry's new content from ``old_bytes``.

    The Updater self-update path applies only the Updater file of each hop
    without staging the whole tree, so it cannot reuse
    :func:`apply_delta_pack` (which walks every entry and touches disk).
    """
    if entry.symlink is not None:
        raise DeltaError(f"{entry.path} 是符号链接，不能用于自更新")
    if entry.old_sha256 is not None and sha256_bytes(old_bytes) != entry.old_sha256:
        raise DeltaError(f"本地文件哈希与差分包不符：{entry.path}")
    if entry.data is not None:
        data = _read_archive_member(archive, entry.data, entry.data_sha256 or "")
        if len(data) != entry.new_size or sha256_bytes(data) != entry.new_sha256:
            raise DeltaError(f"新文件内容哈希不匹配：{entry.path}")
        return bytes(data)
    hdiff = _hdiffpatch()
    patch_bytes = _read_archive_member(archive, entry.patch or "", entry.patch_sha256 or "")
    try:
        data = hdiff.apply(old_bytes, patch_bytes)
    except Exception as exc:  # noqa: BLE001 - third-party extension
        raise DeltaError(f"HDiffPatch 应用失败：{entry.path}（{exc}）") from exc
    if len(data) != entry.new_size or sha256_bytes(data) != entry.new_sha256:
        raise DeltaError(f"补丁结果哈希不匹配：{entry.path}")
    return bytes(data)


def _verify_target(path: Path, rel: str, digest: str, symlinks: dict[str, str] | None) -> None:
    try:
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            target = link_target(path)
            if symlinks is not None and symlinks.get(rel) != target:
                raise DeltaError(SourceMessage("目标文件类型或链接不符：{path}", path=rel))
            actual = sha256_bytes(target.encode("utf-8"))
        elif stat.S_ISREG(mode) and not (symlinks and rel in symlinks):
            actual = sha256_file(path)
        else:
            raise DeltaError(SourceMessage("目标文件类型或链接不符：{path}", path=rel))
    except FileNotFoundError as exc:
        raise DeltaError(SourceMessage("目标文件缺失：{path}", path=rel)) from exc
    except OSError as exc:
        raise DeltaError(SourceMessage("无法读取目标文件：{path}（{error}）", path=rel, error=exc)) from exc
    if actual != digest:
        raise DeltaError(SourceMessage("目标文件哈希不匹配：{path}", path=rel))


def verify_staged_and_local(
    stage_dir: Path,
    old_root: Path,
    expected: dict[str, str],
    *,
    skip: set[str] | frozenset[str] = frozenset(),
    staged: set[str] | None = None,
    symlinks: dict[str, str] | None = None,
    log=None,
) -> None:
    """Hash every target. Only the coordinator reports successful completions."""
    started = time.monotonic()
    if staged is None:
        staged = tree_paths(stage_dir)
    total = len(expected) - len(expected.keys() & skip)
    paths = (rel for rel in expected if rel not in skip)
    done = 0
    last_percent = -5
    last_time = started

    def report() -> None:
        nonlocal last_percent, last_time
        if log is None:
            return
        percent = done * 100 // total if total else 100
        now = time.monotonic()
        if percent >= last_percent + 5 or now - last_time >= 0.25 or done == total:
            log.info(VERIFY_PROGRESS, percent, done, total)
            last_percent, last_time = percent, now

    report()
    # Keep the queue small and wait for readers to close before any fallback
    # can replace the installation. Never retry a missing staged file locally.
    with ThreadPoolExecutor(max_workers=VERIFY_WORKERS, thread_name_prefix="v2-verify") as pool:
        pending = set()
        while done < total:
            while len(pending) < 2 * VERIFY_WORKERS:
                rel = next(paths, None)
                if rel is None:
                    break
                path = (stage_dir if rel in staged else old_root) / rel
                pending.add(pool.submit(_verify_target, path, rel, expected[rel], symlinks))
            finished, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in finished:
                future.result()
            done += len(finished)
            report()
    if log is not None:
        log.info("[v2] 已校验 %d 个目标文件哈希，耗时 %.2f 秒", done, time.monotonic() - started)


__all__ = [
    "VERIFY_WORKERS",
    "VERIFY_PROGRESS",
    "DELTA_SCHEMA",
    "SUPPORTED_FORMAT",
    "SUPPORTED_COMPRESSION",
    "DeltaError",
    "PatchEntry",
    "DeltaPack",
    "StageResult",
    "parse_index",
    "find_entry",
    "apply_entry_bytes",
    "read_delta_pack",
    "apply_delta_pack",
    "verify_staged_and_local",
]
