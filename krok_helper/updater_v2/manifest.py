"""Schema-2 update manifest parsing and validation.

A v2 manifest is signed over its exact JSON bytes.  It contains:

* the complete file table of the target installation (path, sha256, size and
  optional Unix mode/symlink target).  app/runtime are not separated: all files
  participate in the same delta chain;
* ``runtime_files`` retained as metadata for the local install manifest;
* the adjacent-hop delta for the version immediately before this one;
* ``chain``, up to :data:`MAX_CHAIN_VERSIONS` versions ending at this version,
  each carrying the delta that reaches the next entry.

A client at version V can patch to T only if V is a chain entry and every entry
after it has a delta.  Anything else is a full-package fallback.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Iterable

from . import signing

SCHEMA = 2
MAX_CHAIN_VERSIONS = 10
#: A file path is always POSIX-relative.  Windows also rejects backslashes,
#: drive letters and the reserved device names because the updater joins these
#: values onto the installation directory.
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_@+=,.()\[\]{}#%&'~!$^; -][A-Za-z0-9_@+=,.()\[\]{}#%&'~!$^;\- /]*$")
_WINDOWS_BAD = re.compile(r'[<>:"|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_TAG = re.compile(r"^v[0-9]+(?:\.[0-9]+)+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class ManifestError(ValueError):
    """The manifest is malformed or violates the v2 protocol."""


class ChainError(ManifestError):
    """The manifest chain cannot lead from the local version to the target."""


def version_key(value: str) -> tuple[int, ...]:
    """Compare the product's 3/4-segment versions numerically."""
    parts: list[int] = []
    for chunk in str(value).strip().split("."):
        if not chunk.isdigit():
            raise ManifestError(f"版本号无效：{value!r}")
        parts.append(int(chunk))
    if len(parts) < 3:
        raise ManifestError(f"版本号至少需要三段：{value!r}")
    return tuple(parts)


def version_newer(remote: str, local: str) -> bool:
    return version_key(remote) > version_key(local)


def platform_key(platform: str | None = None) -> str:
    import sys

    if platform is not None:
        return platform
    if sys.platform == "win32":
        return "windows-x64"
    if sys.platform.startswith("linux"):
        return "linux-x64"
    return "unsupported"


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise ManifestError(message)


def safe_relative_path(value: object) -> str:
    _expect(isinstance(value, str) and bool(value), "文件路径必须是非空字符串")
    path = str(value)
    _expect(path == path.strip(), f"文件路径包含首尾空白：{path!r}")
    _expect("\\" not in path, f"文件路径不能包含反斜杠：{path!r}")
    _expect(not path.startswith("/"), f"文件路径不能是绝对路径：{path!r}")
    _expect(":" not in path, f"文件路径不能包含盘符：{path!r}")
    parts = path.split("/")
    _expect(all(part not in ("", ".", "..") for part in parts), f"文件路径不能包含空段或 ..：{path!r}")
    _expect(all(part == part.strip() and not part.endswith(".") for part in parts), f"文件路径包含非法段：{path!r}")
    _expect(_SAFE_PATH.match(path) is not None, f"文件路径包含非法字符：{path!r}")
    _expect(_WINDOWS_BAD.search(path) is None, f"文件路径包含 Windows 非法字符：{path!r}")
    for part in parts:
        stem = part.split(".", 1)[0].casefold()
        _expect(stem not in _WINDOWS_RESERVED, f"文件路径使用了 Windows 保留名：{path!r}")
    return path


def _sha256(value: object, what: str) -> str:
    _expect(isinstance(value, str) and _SHA256.fullmatch(value.lower()) is not None, f"{what}不是 sha256")
    return str(value).lower()


def _size(value: object, what: str) -> int:
    _expect(type(value) is int and value >= 0, f"{what}必须是非负整数")
    return int(value)


def _object(value: object, what: str) -> dict[str, Any]:
    _expect(isinstance(value, dict), f"{what}必须是对象")
    return dict(value)


@dataclass(frozen=True)
class FileInfo:
    path: str
    sha256: str
    size: int
    mode: int | None = None
    symlink: str | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"sha256": self.sha256, "size": self.size}
        if self.mode is not None:
            payload["mode"] = self.mode
        if self.symlink is not None:
            payload["symlink"] = self.symlink
        return payload


@dataclass(frozen=True)
class DeltaRef:
    asset: str
    sha256: str
    size: int
    from_version: str
    to_version: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "asset": self.asset,
            "sha256": self.sha256,
            "size": self.size,
            "from_version": self.from_version,
        }


@dataclass(frozen=True)
class ChainEntry:
    version: str
    tag: str
    manifest_asset: str | None
    manifest_sha256: str | None
    manifest_sig_asset: str | None
    delta: DeltaRef | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "tag": self.tag,
            "manifest": self.manifest_asset,
            "manifest_sha256": self.manifest_sha256,
            "manifest_sig": self.manifest_sig_asset,
            "delta": self.delta.as_dict() if self.delta is not None else None,
        }


@dataclass(frozen=True)
class FullPackage:
    asset: str
    sha256: str
    size: int


@dataclass(frozen=True)
class V2Manifest:
    raw: bytes
    schema: int
    platform: str
    version: str
    tag: str
    min_supported: str
    files: dict[str, FileInfo]
    runtime_files: tuple[str, ...]
    updater_path: str
    updater_sha256: str
    full: FullPackage
    delta: DeltaRef | None
    chain: tuple[ChainEntry, ...]
    # Legacy app/runtime part hashes copied from the release's schema-1
    # manifest.  They let the next handoff skip the Updater self-update app-part
    # download and keep the old updater's local state coherent.
    legacy_parts: dict[str, Any] | None = None

    def file(self, path: str) -> FileInfo:
        try:
            return self.files[path]
        except KeyError as exc:
            raise ManifestError(f"目标清单没有文件：{path}") from exc

    def chain_versions(self) -> tuple[str, ...]:
        return tuple(entry.version for entry in self.chain)

    def runtime_set(self) -> frozenset[str]:
        return frozenset(self.runtime_files)


def _parse_file(path: object, payload: object) -> FileInfo:
    rel = safe_relative_path(path)
    info = _object(payload, f"文件 {rel}")
    digest = _sha256(info.get("sha256"), f"文件 {rel} 的 sha256")
    size = _size(info.get("size"), f"文件 {rel} 的 size")
    mode = info.get("mode")
    if mode is not None:
        _expect(type(mode) is int and 0 <= mode <= 0o7777, f"文件 {rel} 的 mode 无效")
    symlink = info.get("symlink")
    if symlink is not None:
        _expect(isinstance(symlink, str) and bool(symlink), f"文件 {rel} 的 symlink 无效")
        _expect("\x00" not in symlink and "\n" not in symlink, f"文件 {rel} 的 symlink 非法")
    return FileInfo(rel, digest, size, mode, symlink)


def _parse_delta(payload: object, *, from_version: str, to_version: str) -> DeltaRef:
    data = _object(payload, "delta")
    asset = data.get("asset")
    _expect(isinstance(asset, str) and asset and "/" not in asset and "\\" not in asset, "delta.asset 无效")
    declared_from = data.get("from_version")
    _expect(isinstance(declared_from, str) and version_key(declared_from) == version_key(from_version),
            f"delta.from_version 与链不一致：{declared_from!r}")
    return DeltaRef(
        asset=str(asset),
        sha256=_sha256(data.get("sha256"), "delta.sha256"),
        size=_size(data.get("size"), "delta.size"),
        from_version=declared_from,
        to_version=to_version,
    )


def _parse_chain(raw: object, *, version: str, tag: str) -> tuple[ChainEntry, ...]:
    _expect(isinstance(raw, list) and raw, "chain 必须是非空数组")
    _expect(len(raw) <= MAX_CHAIN_VERSIONS, f"chain 超过 {MAX_CHAIN_VERSIONS} 个版本")
    entries: list[ChainEntry] = []
    previous: str | None = None
    for index, item in enumerate(raw):
        entry = _object(item, f"chain[{index}]")
        entry_version = entry.get("version")
        _expect(isinstance(entry_version, str), f"chain[{index}].version 无效")
        version_key(entry_version)
        entry_tag = entry.get("tag")
        _expect(isinstance(entry_tag, str) and _TAG.fullmatch(entry_tag) is not None,
                f"chain[{index}].tag 无效")
        if previous is not None:
            _expect(version_key(entry_version) > version_key(previous), "chain 版本必须严格递增")
        manifest_asset = entry.get("manifest")
        if manifest_asset is not None:
            _expect(isinstance(manifest_asset, str) and manifest_asset and "/" not in manifest_asset,
                    f"chain[{index}].manifest 无效")
        manifest_sha = entry.get("manifest_sha256")
        if manifest_sha is not None:
            manifest_sha = _sha256(manifest_sha, f"chain[{index}].manifest_sha256")
        sig_asset = entry.get("manifest_sig")
        if sig_asset is not None:
            _expect(isinstance(sig_asset, str) and sig_asset and "/" not in sig_asset,
                    f"chain[{index}].manifest_sig 无效")
        delta_raw = entry.get("delta")
        delta: DeltaRef | None = None
        if index == 0:
            _expect(delta_raw is None, "chain 首个版本不能带 delta")
        else:
            _expect(delta_raw is not None, f"chain[{index}] 缺少相邻版本 delta")
            delta = _parse_delta(delta_raw, from_version=previous or "", to_version=entry_version)
        entries.append(ChainEntry(entry_version, entry_tag, manifest_asset, manifest_sha, sig_asset, delta))
        previous = entry_version
    _expect(entries[-1].version == version, "chain 最后一项必须等于 manifest.version")
    _expect(entries[-1].tag == tag, "chain 最后一项的 tag 必须等于 manifest.tag")
    return tuple(entries)


def parse_manifest(
    raw: bytes | str | dict[str, Any],
    *,
    signature: str | None = None,
    public_key: bytes | None = None,
    verify: bool = True,
    expected_platform: str | None = None,
) -> V2Manifest:
    """Parse and validate a v2 manifest.

    ``raw`` must be the exact signed bytes when ``verify`` is true.  Passing a
    dict is only supported for unsigned unit-test fixtures.
    """
    if isinstance(raw, bytes):
        raw_bytes = raw
    elif isinstance(raw, str):
        raw_bytes = raw.encode("utf-8")
    else:
        raw_bytes = json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if verify:
        if signature is None:
            raise ManifestError("v2 清单缺少签名")
        signing.verify_manifest(raw_bytes, signature, public_key)
    try:
        payload = json.loads(raw_bytes)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ManifestError("v2 清单不是合法 JSON") from exc
    data = _object(payload, "manifest")
    _expect(data.get("schema") == SCHEMA, "v2 清单 schema 必须为 2")
    platform = data.get("platform")
    expected = platform_key(expected_platform)
    _expect(isinstance(platform, str) and platform == expected,
            f"v2 清单平台不匹配：{platform!r} != {expected!r}")
    version = data.get("version")
    _expect(isinstance(version, str), "manifest.version 无效")
    version_key(version)
    tag = data.get("tag")
    _expect(isinstance(tag, str) and _TAG.fullmatch(tag) is not None, "manifest.tag 无效")
    _expect(tag[1:] == version, "manifest.tag 与 version 不一致")
    min_supported = data.get("min_supported")
    _expect(isinstance(min_supported, str), "manifest.min_supported 无效")
    _expect(version_key(min_supported) <= version_key(version), "min_supported 不能高于当前版本")

    raw_files = _object(data.get("files"), "files")
    _expect(raw_files, "manifest.files 不能为空")
    files: dict[str, FileInfo] = {}
    folded: set[str] = set()
    for path, payload_item in raw_files.items():
        info = _parse_file(path, payload_item)
        key = info.path.casefold()
        _expect(key not in folded, f"文件路径大小写重复：{info.path}")
        folded.add(key)
        files[info.path] = info

    runtime_raw = data.get("runtime_files")
    _expect(isinstance(runtime_raw, list), "manifest.runtime_files 必须是数组")
    runtime_files: list[str] = []
    seen_runtime: set[str] = set()
    for value in runtime_raw:
        rel = safe_relative_path(value)
        _expect(rel not in seen_runtime, f"runtime_files 重复：{rel}")
        _expect(rel in files, f"runtime_files 不在 files 中：{rel}")
        seen_runtime.add(rel)
        runtime_files.append(rel)

    updater = _object(data.get("updater"), "updater")
    updater_path = safe_relative_path(updater.get("path"))
    updater_info = files.get(updater_path)
    _expect(updater_info is not None, "updater.path 不在 files 中")
    _expect(_sha256(updater.get("sha256"), "updater.sha256") == updater_info.sha256,
            "updater.sha256 与 files 不一致")

    full_raw = _object(data.get("full"), "full")
    full_asset = full_raw.get("asset")
    _expect(isinstance(full_asset, str) and full_asset and "/" not in full_asset, "full.asset 无效")
    full = FullPackage(
        asset=str(full_asset),
        sha256=_sha256(full_raw.get("sha256"), "full.sha256"),
        size=_size(full_raw.get("size"), "full.size"),
    )

    chain = _parse_chain(data.get("chain"), version=version, tag=tag)
    delta_raw = data.get("delta")
    delta: DeltaRef | None = None
    if delta_raw is not None:
        _expect(len(chain) >= 2, "只有单版本链时不能声明 delta")
        previous = chain[-2].version
        delta = _parse_delta(delta_raw, from_version=previous, to_version=version)

    legacy_parts_raw = data.get("legacy_parts")
    legacy_parts: dict[str, Any] | None = None
    if legacy_parts_raw is not None:
        legacy_parts = _object(legacy_parts_raw, "legacy_parts")
        _expect(legacy_parts, "legacy_parts 不能为空")
        for part_id, part in legacy_parts.items():
            _expect(isinstance(part_id, str) and part_id, "legacy_parts 的 part id 无效")
            payload_part = _object(part, f"legacy_parts.{part_id}")
            if payload_part.get("sha256") is not None:
                _sha256(payload_part["sha256"], f"legacy_parts.{part_id}.sha256")
            targets = payload_part.get("targets")
            if targets is not None:
                _expect(isinstance(targets, list) and all(isinstance(item, str) for item in targets),
                        f"legacy_parts.{part_id}.targets 无效")
            legacy_parts[part_id] = payload_part

    return V2Manifest(
        raw=raw_bytes,
        schema=SCHEMA,
        platform=platform,
        version=version,
        tag=tag,
        min_supported=min_supported,
        files=files,
        runtime_files=tuple(runtime_files),
        updater_path=updater_path,
        updater_sha256=updater_info.sha256,
        full=full,
        delta=delta,
        chain=chain,
        legacy_parts=legacy_parts,
    )


@dataclass(frozen=True)
class Hop:
    from_version: str
    entry: ChainEntry

    @property
    def to_version(self) -> str:
        return self.entry.version

    @property
    def delta(self) -> DeltaRef:
        if self.entry.delta is None:  # pragma: no cover - guarded by plan_chain
            raise ChainError("链中相邻版本缺少 delta")
        return self.entry.delta


def plan_chain(manifest: V2Manifest, local_version: str) -> tuple[Hop, ...]:
    """Return the ordered adjacent hops from ``local_version`` to the target."""
    local_key = version_key(local_version)
    if local_key >= version_key(manifest.version):
        raise ChainError("目标版本不高于本地版本")
    if local_key < version_key(manifest.min_supported):
        raise ChainError("本地版本低于 min_supported")
    chain = manifest.chain
    if len(chain) > MAX_CHAIN_VERSIONS:
        raise ChainError("chain 过长")
    index = None
    for position, entry in enumerate(chain):
        if version_key(entry.version) == local_key:
            index = position
            break
    if index is None:
        raise ChainError("本地版本不在链上")
    if index == len(chain) - 1:
        raise ChainError("本地版本已是链尾但目标版本更高")
    hops: list[Hop] = []
    for position in range(index + 1, len(chain)):
        entry = chain[position]
        if entry.delta is None:
            raise ChainError("链中相邻版本缺少 delta")
        hops.append(Hop(chain[position - 1].version, entry))
    return tuple(hops)


def chain_versions(manifest: V2Manifest) -> Iterable[str]:
    return (entry.version for entry in manifest.chain)


__all__ = [
    "SCHEMA",
    "MAX_CHAIN_VERSIONS",
    "ManifestError",
    "ChainError",
    "FileInfo",
    "DeltaRef",
    "ChainEntry",
    "FullPackage",
    "V2Manifest",
    "Hop",
    "version_key",
    "version_newer",
    "platform_key",
    "safe_relative_path",
    "parse_manifest",
    "plan_chain",
    "chain_versions",
]
