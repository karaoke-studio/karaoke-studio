"""Build the Updater v2 manifest and adjacent-version HDiffPatch delta pack.

The script runs after the normal platform build has produced the full package
and the unpacked application directory.  It is platform-neutral: pass
``--platform windows-x64`` with ``dist/windows``, ``--platform windows-arm64``
with ``dist/windows-arm64`` or ``--platform linux-x64`` with ``dist/linux``.

Windows CI passes ``--tree-dir dist/windows/release-tree/Lin-K Lyrics`` and
``--files-index dist/windows/release-tree-files.json`` so the v2 manifest and
delta use the same canonical bytes/hashes as the app part, runtime part and
full zip.  Other callers may omit both and point ``--app-dir`` at their tree.

Outputs next to the full package:

* ``<ASSET_BASE>-v2.json`` -- signed schema-2 manifest;
* ``<ASSET_BASE>-v2.json.sig`` -- base64 Ed25519 signature of the exact JSON
  bytes (reuses the Sparkle EdDSA key pair when configured);
* ``<ASSET_BASE>-delta-v{prev}-to-v{new}.zip`` -- one adjacent hop.

The previous release's full ZIP is required to generate a delta.  CI downloads
it (and the previous v2 manifest when present) into ``<dist-root>/prev``.
Without a previous ZIP the script still writes a single-version manifest so a
future release can start a chain, but no delta is published.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from krok_helper.updater_app.version import UPDATER_VERSION  # noqa: E402
from krok_helper.updater_v2 import manifest as v2_manifest  # noqa: E402
from krok_helper.updater_v2 import signing  # noqa: E402
from krok_helper.updater_v2.hashing import file_mode, sha256_bytes, sha256_file, sha256_path  # noqa: E402


def _force_utf8_stdio() -> None:
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


_force_utf8_stdio()

ASSET_BASES = {
    "windows-x64": "KaraokeStudio-windows",
    "windows-arm64": "KaraokeStudio-windows-arm64",
    "linux-x64": "KaraokeStudio-linux",
}
APP_DIR_NAMES = {
    "windows-x64": "Lin-K Lyrics",
    "windows-arm64": "Lin-K Lyrics",
    "linux-x64": "Lin-K Lyrics",
}
UPDATER_NAMES = {
    "windows-x64": "Updater.exe",
    "windows-arm64": "Updater.exe",
    "linux-x64": "Updater",
}
LOCAL_MANIFEST_NAMES = {
    "_internal/.installed_manifest.json",
    "_internal/.installed_manifest_v2.json",
}
MAX_CHAIN = v2_manifest.MAX_CHAIN_VERSIONS


class BuildError(SystemExit):
    pass


@dataclass(frozen=True)
class TreeEntry:
    sha256: str
    size: int
    mode: int
    symlink: str | None


def _iter_tree(root: Path):
    """Yield files and symlinks below ``root`` without following symlinked dirs."""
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


class TreeSource:
    """Read a previous release's files from its full ZIP or an app directory."""

    def __init__(self, *, zip_path: Path | None = None, root: Path | None = None):
        self._zip: zipfile.ZipFile | None = None
        self._root = root
        self._prefix = ""
        self.entries: dict[str, TreeEntry] = {}
        if zip_path is not None:
            self._zip = zipfile.ZipFile(str(zip_path))
            self._prefix = _detect_prefix(self._zip)
            for info in self._zip.infolist():
                if info.is_dir():
                    continue
                rel = _strip_prefix(info.filename, self._prefix)
                if not rel or rel in LOCAL_MANIFEST_NAMES:
                    continue
                data = self._zip.read(info.filename)
                symlink = _zip_symlink_target(info, data)
                if symlink is not None:
                    encoded = symlink.encode("utf-8")
                    self.entries[rel] = TreeEntry(sha256_bytes(encoded), len(encoded),
                                                  (info.external_attr >> 16) & 0o7777, symlink)
                else:
                    self.entries[rel] = TreeEntry(sha256_bytes(data), len(data),
                                                  (info.external_attr >> 16) & 0o7777, None)
        elif root is not None:
            for path in _iter_tree(root):
                rel = path.relative_to(root).as_posix()
                if rel in LOCAL_MANIFEST_NAMES:
                    continue
                digest, size, symlink = sha256_path(path)
                self.entries[rel] = TreeEntry(digest, size, file_mode(path), symlink)
        else:  # pragma: no cover - internal misuse
            raise ValueError("TreeSource needs zip_path or root")

    def close(self) -> None:
        if self._zip is not None:
            self._zip.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    def read(self, rel: str) -> bytes:
        if self._zip is not None:
            return self._zip.read(self._prefix + rel)
        if self._root is None:  # pragma: no cover
            raise BuildError("no source")
        return (self._root / rel).read_bytes()


def _detect_prefix(archive: zipfile.ZipFile) -> str:
    names = [info.filename for info in archive.infolist() if not info.is_dir()]
    if not names:
        return ""
    first = names[0].split("/", 1)[0]
    if all(name.startswith(first + "/") for name in names):
        return first + "/"
    return ""


def _strip_prefix(name: str, prefix: str) -> str:
    return name[len(prefix):] if prefix and name.startswith(prefix) else name


def _zip_symlink_target(info: zipfile.ZipInfo, data: bytes) -> str | None:
    mode = (info.external_attr >> 16) & 0o170000
    if mode != stat.S_IFLNK:
        return None
    try:
        return data.decode("utf-8").replace("\\", "/")
    except UnicodeDecodeError:
        return None


def current_tree(root: Path) -> dict[str, TreeEntry]:
    entries: dict[str, TreeEntry] = {}
    for path in _iter_tree(root):
        rel = path.relative_to(root).as_posix()
        if rel in LOCAL_MANIFEST_NAMES:
            continue
        digest, size, symlink = sha256_path(path)
        entries[rel] = TreeEntry(digest, size, file_mode(path), symlink)
    return entries


def tree_from_index(index_path: Path) -> dict[str, TreeEntry]:
    """Load the canonical hash index written by build_parts (single hash pass)."""
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildError(f"无法读取 canonical 文件索引 {index_path}: {exc}") from exc
    if not isinstance(payload, dict) or not payload:
        raise BuildError(f"canonical 文件索引为空：{index_path}")
    entries: dict[str, TreeEntry] = {}
    for rel, info in payload.items():
        if rel in LOCAL_MANIFEST_NAMES:
            continue
        if not isinstance(info, dict):
            raise BuildError(f"canonical 索引条目无效：{rel}")
        entries[str(rel)] = TreeEntry(
            sha256=str(info.get("sha256") or "").lower(),
            size=int(info.get("size") or 0),
            mode=int(info["mode"]) if info.get("mode") is not None else 0o644,
            symlink=info.get("symlink"),
        )
    return entries


def runtime_files(entries: Iterable[str]) -> list[str]:
    """Files owned by the reusable runtime part: ``_internal`` minus app code."""
    app_owned = ("_internal/krok_helper/", "_internal/strange_uta_game/")
    result = []
    for rel in sorted(entries):
        if not rel.startswith("_internal/"):
            continue
        if rel in LOCAL_MANIFEST_NAMES or any(rel.startswith(prefix) for prefix in app_owned):
            continue
        result.append(rel)
    return result


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    return info


def _write_member(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    archive.writestr(_zip_info(name), data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)


def build_delta_pack(
    *,
    old: TreeSource,
    new_root: Path,
    new_entries: dict[str, TreeEntry],
    output: Path,
    from_version: str,
    to_version: str,
    skip_paths: set[str] | frozenset[str] = frozenset(),
) -> dict:
    """Create one adjacent delta pack and return its index payload.

    ``skip_paths`` is the runtime file set.  Runtime is never diffed: those
    files are delivered by the reusable runtime part and must not appear in a
    delta pack (the full ZIP may legitimately contain a newer fresh runtime
    than the reused part).
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    changed: list[dict] = []
    patch_index = 0
    removed = sorted(set(old.entries) - set(new_entries) - set(skip_paths))
    with zipfile.ZipFile(str(output), "w") as archive:
        for rel in sorted(new_entries):
            if rel in skip_paths:
                continue
            entry = new_entries[rel]
            previous = old.entries.get(rel)
            if previous is not None and previous.sha256 == entry.sha256 and previous.symlink == entry.symlink:
                continue
            item: dict = {
                "path": rel,
                "old_sha256": previous.sha256 if previous is not None else None,
                "new_sha256": entry.sha256,
                "new_size": entry.size,
                "mode": entry.mode,
            }
            if entry.symlink is not None:
                item["symlink"] = entry.symlink
            elif previous is None or previous.symlink is not None or previous.sha256 != entry.sha256:
                # Type changes and brand-new files carry the target bytes
                # directly; an HDiffPatch over a symlink target string would be
                # meaningless.
                if previous is None or previous.symlink is not None:
                    data_name = f"files/{patch_index:05d}.bin"
                    data = (new_root / rel).read_bytes()
                    if sha256_bytes(data) != entry.sha256:
                        raise BuildError(f"打包期间文件发生变化：{rel}")
                    _write_member(archive, data_name, data)
                    item["data"] = data_name
                    item["data_sha256"] = entry.sha256
                    patch_index += 1
                else:
                    import hdiffpatch

                    old_data = old.read(rel)
                    new_data = (new_root / rel).read_bytes()
                    if sha256_bytes(old_data) != previous.sha256 or sha256_bytes(new_data) != entry.sha256:
                        raise BuildError(f"打包期间文件发生变化：{rel}")
                    patch = hdiffpatch.diff(old_data, new_data, hdiffpatch.COMPRESSION_ZSTD)
                    patch_name = f"patches/{patch_index:05d}.hdiff"
                    _write_member(archive, patch_name, patch)
                    item["patch"] = patch_name
                    item["patch_sha256"] = sha256_bytes(patch)
                    patch_index += 1
            changed.append(item)
        index = {
            "schema": 1,
            "from_version": from_version,
            "to_version": to_version,
            "format": "hdiffpatch",
            "compression": "zstd",
            "files": changed,
            "removed": removed,
        }
        _write_member(archive, "index.json", json.dumps(index, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    return index


def _delta_ref(asset: str, path: Path, from_version: str) -> dict:
    return {
        "asset": asset,
        "sha256": sha256_file(path),
        "size": path.stat().st_size,
        "from_version": from_version,
    }


def _version_from_legacy(path: Path) -> str | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = payload.get("version") if isinstance(payload, dict) else None
    return value if isinstance(value, str) else None


def _load_prev_manifest(
    prev_dir: Path,
    asset_base: str,
    platform: str,
    public_key: bytes,
    *,
    require_signature: bool = False,
) -> tuple[dict | None, bytes | None]:
    """Load the previous v2 manifest only if its signature verifies.

    Its chain is copied into the new manifest and re-signed, so an unverified
    previous manifest must never be trusted.  With ``require_signature`` a
    missing or invalid signature fails the build; otherwise the chain is
    dropped and this release forces a full migration.
    """
    path = prev_dir / f"{asset_base}-v2.json"
    if not path.is_file():
        return None, None
    raw = path.read_bytes()
    sig_path = path.with_name(path.name + ".sig")
    try:
        if not sig_path.is_file():
            raise v2_manifest.ManifestError(f"缺少签名文件 {sig_path.name}")
        signature = sig_path.read_text(encoding="ascii")
        parsed = v2_manifest.parse_manifest(raw, signature=signature, public_key=public_key,
                                           expected_platform=platform)
    except Exception as exc:  # noqa: BLE001
        if require_signature:
            raise BuildError(f"上一版 v2 清单签名校验失败，拒绝沿用其版本链：{exc}") from exc
        print(f"  ! 上一版 v2 清单未通过签名校验（忽略链）：{exc}")
        return None, raw
    return parsed, raw


def _chain_from_previous(
    *,
    previous: v2_manifest.V2Manifest | None,
    previous_raw: bytes | None,
    prev_version: str,
    prev_tag: str,
    new_version: str,
    new_tag: str,
    manifest_asset: str,
    delta_ref: dict | None,
) -> list[dict]:
    chain: list[dict] = []
    if previous is not None and previous.version == prev_version:
        chain = [entry.as_dict() for entry in previous.chain]
        if chain and chain[-1]["version"] == prev_version:
            chain[-1]["manifest"] = manifest_asset
            chain[-1]["manifest_sha256"] = sha256_bytes(previous_raw or b"")
            chain[-1]["manifest_sig"] = manifest_asset + ".sig"
    if not chain:
        chain = [{
            "version": prev_version,
            "tag": prev_tag,
            "manifest": None,
            "manifest_sha256": None,
            "manifest_sig": None,
            "delta": None,
        }]
    chain.append({
        "version": new_version,
        "tag": new_tag,
        "manifest": manifest_asset,
        "manifest_sha256": None,
        "manifest_sig": None,
        "delta": delta_ref,
    })
    chain = chain[-MAX_CHAIN:]
    # The oldest retained version becomes the new chain base: its delta pointed
    # at a version we just dropped, and the parser requires a base entry to have
    # no delta.  The next entry's delta still points at this retained base.
    chain[0]["delta"] = None
    return chain


def _write_json(path: Path, payload: dict) -> bytes:
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return raw


def _remove_outputs(dist_root: Path, asset_base: str) -> None:
    for path in dist_root.glob(f"{asset_base}-v2.json*"):
        path.unlink(missing_ok=True)
    for path in dist_root.glob(f"{asset_base}-delta-*.zip"):
        path.unlink(missing_ok=True)


def run(args) -> int:
    platform = args.platform
    asset_base = args.asset_base or ASSET_BASES[platform]
    dist_root: Path = args.dist_root
    prev_dir: Path = args.prev_dir or (dist_root / "prev")
    app_dir: Path = args.app_dir or (dist_root / APP_DIR_NAMES[platform])
    tree_dir: Path = getattr(args, "tree_dir", None) or app_dir
    files_index: Path | None = getattr(args, "files_index", None)
    full_zip = dist_root / f"{asset_base}.zip"
    updater_name = args.updater_name or UPDATER_NAMES[platform]
    if not tree_dir.is_dir():
        raise BuildError(f"找不到应用目录：{tree_dir}")
    if not full_zip.is_file():
        raise BuildError(f"找不到全量包：{full_zip}")
    if not (tree_dir / updater_name).is_file():
        raise BuildError(f"找不到更新器：{tree_dir / updater_name}")

    public_text = (
        os.environ.get("KROK_UPDATE_PUBLIC_KEY", "").strip()
        or os.environ.get("KROK_SPARKLE_PUBLIC_ED_KEY", "").strip()
    )
    private_text = (
        os.environ.get("KROK_UPDATE_PRIVATE_KEY", "").strip()
        or os.environ.get("KROK_SPARKLE_PRIVATE_ED_KEY", "").strip()
    )
    if not public_text or not private_text:
        if args.require_signature:
            raise BuildError("缺少 v2 更新签名密钥（KROK_SPARKLE_PRIVATE_ED_KEY / PUBLIC_ED_KEY）")
        print("未配置 v2 更新签名密钥，跳过 v2 清单与差分包生成。")
        _remove_outputs(dist_root, asset_base)
        return 0
    try:
        private_key = signing.private_key_bytes(private_text)
        derived_public = signing.public_key_for_private(private_key)
        public_key = signing._decode_b64(public_text, "更新公钥")
    except signing.SignatureError as exc:
        raise BuildError(f"v2 更新签名密钥无效：{exc}") from exc
    if len(public_key) != 32 or public_key != derived_public:
        raise BuildError("v2 更新公私钥不匹配")
    public_key = derived_public

    # Never leave stale v2 assets from an earlier build in the upload set.
    _remove_outputs(dist_root, asset_base)

    version = read_app_version()
    new_tag = args.tag or f"v{version}"
    if new_tag != f"v{version}":
        raise BuildError(f"--tag {new_tag} 与 APP_VERSION {version} 不一致")

    print(f"== Updater v2 清单 v{version}（{platform}）==")
    new_entries = tree_from_index(files_index) if files_index else current_tree(tree_dir)
    new_version = version
    previous, previous_raw = _load_prev_manifest(
        prev_dir, asset_base, platform, public_key, require_signature=args.require_signature
    )
    prev_version = previous.version if previous is not None else _version_from_legacy(prev_dir / f"{asset_base}.json")
    if not prev_version and args.prev_tag:
        # Linux has no legacy manifest; CI supplies the previous tag explicitly.
        prev_version = args.prev_tag[1:] if args.prev_tag.startswith("v") else args.prev_tag
    prev_tag = args.prev_tag or (f"v{prev_version}" if prev_version else "")
    prev_full = prev_dir / f"{asset_base}.zip"
    delta_ref: dict | None = None
    delta_name = f"{asset_base}-delta-v{prev_version}-to-v{new_version}.zip" if prev_version else ""

    allow_legacy_base = bool(getattr(args, "allow_legacy_base", False))
    if (previous is not None or allow_legacy_base) and prev_version and prev_version != new_version and prev_full.is_file():
        if v2_manifest.version_key(prev_version) >= v2_manifest.version_key(new_version):
            raise BuildError(f"上一版版本号 {prev_version} 不低于当前 {new_version}")
        print(f"  生成相邻差分包 v{prev_version} → v{new_version} ...")
        with TreeSource(zip_path=prev_full) as old:
            index = build_delta_pack(
                old=old,
                new_root=tree_dir,
                new_entries=new_entries,
                output=dist_root / delta_name,
                from_version=prev_version,
                to_version=new_version,
            )
        delta_ref = _delta_ref(delta_name, dist_root / delta_name, prev_version)
        print(f"  + {delta_name}（{delta_ref['size'] / 1024 / 1024:.1f} MB，"
              f"{len(index['files'])} 个改动 / {len(index['removed'])} 个删除）")
    else:
        if previous is None:
            print("  上一版没有 v2 清单：本版本强制全量迁移，不生成差分包。")
        else:
            print("  没有可用的上一版全量包，本次不生成差分包。")

    if not prev_version or prev_version == new_version or delta_ref is None:
        # No usable previous release/delta: the chain contains only this version
        # and every old client must full-update into it.
        chain = [{
            "version": new_version,
            "tag": new_tag,
            "manifest": f"{asset_base}-v2.json",
            "manifest_sha256": None,
            "manifest_sig": None,
            "delta": None,
        }]
    else:
        chain = _chain_from_previous(
            previous=previous,
            previous_raw=previous_raw,
            prev_version=prev_version,
            prev_tag=prev_tag or new_tag,
            new_version=new_version,
            new_tag=new_tag,
            manifest_asset=f"{asset_base}-v2.json",
            delta_ref=delta_ref,
        )

    payload = {
        "schema": v2_manifest.SCHEMA,
        "platform": platform,
        "version": new_version,
        "tag": new_tag,
        # Updater 的行为版本独立于发布版本，只有用户明确允许时才可提升，
        # 客户端据此决定是否在安装前替换自己（docs/auto_update.md §8.4）。
        "min_supported": chain[0]["version"],
        "files": {rel: {
            "sha256": entry.sha256,
            "size": entry.size,
            **({"mode": entry.mode} if platform == "linux-x64" else {}),
            **({"symlink": entry.symlink} if entry.symlink is not None else {}),
        } for rel, entry in sorted(new_entries.items())},
        "runtime_files": runtime_files(new_entries),
        "updater": {
            "path": updater_name,
            "sha256": new_entries[updater_name].sha256,
            "version": UPDATER_VERSION,
        },
        "full": {"asset": full_zip.name, "sha256": sha256_file(full_zip), "size": full_zip.stat().st_size},
        "delta": delta_ref,
        "chain": chain,
    }
    # Validate our own output before signing it.
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    v2_manifest.parse_manifest(raw, verify=False, expected_platform=platform)
    if delta_ref is not None:
        if chain[-2]["version"] != prev_version or chain[-1]["delta"] != delta_ref:
            raise BuildError("内部错误：链与差分包引用不一致")
    signature = signing.sign_manifest(raw, private_key)
    parsed_sig = signing._decode_b64(signature, "生成的签名")
    from krok_helper.updater_v2 import ed25519

    if not ed25519.verify(public_key, parsed_sig, raw):
        raise BuildError("内部错误：生成的清单签名未通过自检")
    manifest_path = dist_root / f"{asset_base}-v2.json"
    _write_json(manifest_path, payload)
    (manifest_path.with_name(manifest_path.name + ".sig")).write_text(signature, encoding="ascii")
    print(f"  + {manifest_path.name}")
    print(f"  + {manifest_path.name}.sig")
    print(f"  链长度：{len(chain)}（{chain[0]['version']} → {chain[-1]['version']}）")
    return 0


def read_app_version() -> str:
    import re

    text = (ROOT / "krok_helper" / "config.py").read_text(encoding="utf-8")
    match = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', text)
    if not match:
        raise BuildError("无法从 krok_helper/config.py 解析 APP_VERSION")
    return match.group(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--platform", choices=sorted(ASSET_BASES), required=True)
    parser.add_argument("--dist-root", type=Path, required=True)
    parser.add_argument("--prev-dir", type=Path, default=None)
    parser.add_argument("--app-dir", type=Path, default=None)
    parser.add_argument("--tree-dir", type=Path, default=None,
                        help="canonical release tree (defaults to --app-dir)")
    parser.add_argument("--files-index", type=Path, default=None,
                        help="build_parts canonical hash index; avoids re-hashing the tree")
    parser.add_argument("--asset-base", default=None)
    parser.add_argument("--updater-name", default=None)
    parser.add_argument("--tag", default=None)
    parser.add_argument("--prev-tag", default=None)
    parser.add_argument("--allow-legacy-base", action="store_true",
                        help="test/bootstrap only: build a delta from a legacy full zip with no previous v2 manifest")
    parser.add_argument("--require-signature", action="store_true")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except BuildError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
