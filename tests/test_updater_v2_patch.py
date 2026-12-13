"""HDiffPatch delta pack parsing, application and tamper rejection."""

from __future__ import annotations

import json
import shutil
import threading
import zipfile
from pathlib import Path

import pytest

from krok_helper.updater_v2 import patch
from tests.updater_v2_fixtures import load_build_delta, make_app


def test_verifier_reads_each_file_once_with_bounded_concurrency(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    expected = {}
    for index in range(40):
        name = f"file-{index}"
        data = name.encode()
        (tmp_path / name).write_bytes(data)
        if index % 2:
            data += b"-updated"
            (stage / name).write_bytes(data)
        expected[name] = patch.sha256_bytes(data)

    barrier = threading.Barrier(2, timeout=5)
    readers = set()
    reads = []
    lock = threading.Lock()
    original = patch.sha256_file

    def read(path):
        with lock:
            readers.add(threading.get_ident())
            reads.append(path.name)
            first_pair = len(reads) <= 2
        if first_pair:
            barrier.wait()
        return original(path)

    monkeypatch.setattr(patch, "VERIFY_WORKERS", 2)
    monkeypatch.setattr(patch, "sha256_file", read)
    patch.verify_staged_and_local(stage, tmp_path, expected)
    assert sorted(reads) == sorted(expected)
    assert len(readers) == 2
    assert not readers.intersection(thread.ident for thread in threading.enumerate())


def test_verifier_rejects_missing_stage_even_when_local_hash_matches(tmp_path):
    (tmp_path / "file").write_bytes(b"contents")
    with pytest.raises(patch.DeltaError, match="缺失"):
        patch.verify_staged_and_local(
            tmp_path / "stage", tmp_path, {"file": patch.sha256_bytes(b"contents")}, staged={"file"},
        )


def test_verifier_rejects_regular_file_with_same_digest_as_link(tmp_path):
    (tmp_path / "link").write_bytes(b"target")
    with pytest.raises(patch.DeltaError, match="类型或链接"):
        patch.verify_staged_and_local(
            tmp_path / "stage", tmp_path, {"link": patch.sha256_bytes(b"target")},
            staged=set(), symlinks={"link": "target"},
        )


def _pack(tmp_path: Path, old_marker: str, new_marker: str, *, extra=None, removed=None):
    old = make_app(tmp_path / "old", old_marker)
    new = make_app(tmp_path / "new", new_marker, extra=extra)
    for rel in removed or []:
        (new / rel).unlink()
    new_tree = load_build_delta().current_tree(new)
    with load_build_delta().TreeSource(root=old) as source:
        output = tmp_path / "delta.zip"
        index = load_build_delta().build_delta_pack(
            old=source,
            new_root=new,
            new_entries=new_tree,
            output=output,
            from_version="1.0.0",
            to_version="1.0.1",
        )
    return old, new, output, index


def test_delta_pack_applies_to_staging(tmp_path) -> None:
    old, new, pack_path, index = _pack(
        tmp_path,
        "old",
        "new",
        extra={"_internal/krok_helper/new.py": b"new file\n"},
        removed=["_internal/strange_uta_game/s.txt"],
    )
    stage = tmp_path / "stage"
    stage.mkdir()
    parsed, archive = patch.read_delta_pack(pack_path)
    try:
        result = patch.apply_delta_pack(
            parsed,
            archive,
            old_root=old,
            stage_dir=stage,
            expected_from="1.0.0",
            expected_to="1.0.1",
        )
    finally:
        archive.close()
    assert (stage / "Lin-K Lyrics.exe").read_bytes() == (new / "Lin-K Lyrics.exe").read_bytes()
    assert (stage / "_internal/krok_helper/new.py").read_bytes() == b"new file\n"
    assert "_internal/strange_uta_game/s.txt" in result.removed
    assert index["format"] == "hdiffpatch"


def test_delta_pack_rejects_wrong_old_hash(tmp_path) -> None:
    old, _new, pack_path, _index = _pack(tmp_path, "old", "new")
    (old / "Lin-K Lyrics.exe").write_bytes(b"tampered")
    stage = tmp_path / "stage"
    stage.mkdir()
    parsed, archive = patch.read_delta_pack(pack_path)
    try:
        with pytest.raises(patch.DeltaError, match="哈希"):
            patch.apply_delta_pack(
                parsed, archive, old_root=old, stage_dir=stage,
                expected_from="1.0.0", expected_to="1.0.1",
            )
    finally:
        archive.close()


def test_delta_pack_rejects_path_traversal(tmp_path) -> None:
    pack = tmp_path / "bad.zip"
    with zipfile.ZipFile(pack, "w") as archive:
        archive.writestr("index.json", json.dumps({
            "schema": 1, "from_version": "1.0.0", "to_version": "1.0.1",
            "format": "hdiffpatch", "compression": "zstd", "files": [{
                "path": "../evil", "new_sha256": "0" * 64, "new_size": 1,
                "data": "files/x", "data_sha256": "0" * 64,
            }], "removed": [],
        }))
    with pytest.raises(patch.DeltaError):
        parsed, archive = patch.read_delta_pack(pack)
        archive.close()


def test_chained_hops_update_same_file_twice(tmp_path) -> None:
    old, mid, pack1, _ = _pack(tmp_path, "one", "two")
    mid2 = tmp_path / "mid2"
    shutil.copytree(mid, mid2)
    (mid2 / "Lin-K Lyrics.exe").write_bytes(b"three")
    tree = load_build_delta().current_tree(mid2)
    with load_build_delta().TreeSource(root=mid) as source:
        pack2 = tmp_path / "delta2.zip"
        load_build_delta().build_delta_pack(
            old=source, new_root=mid2, new_entries=tree, output=pack2,
            from_version="1.0.1", to_version="1.0.2",
        )
    stage = tmp_path / "stage"
    stage.mkdir()
    for path, expected_from, expected_to in (
        (pack1, "1.0.0", "1.0.1"), (pack2, "1.0.1", "1.0.2"),
    ):
        parsed, archive = patch.read_delta_pack(path)
        try:
            patch.apply_delta_pack(
                parsed, archive, old_root=old, stage_dir=stage,
                expected_from=expected_from, expected_to=expected_to,
            )
        finally:
            archive.close()
    assert (stage / "Lin-K Lyrics.exe").read_bytes() == b"three"
