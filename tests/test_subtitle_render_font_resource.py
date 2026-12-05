"""Physical face transfer, including fonts unavailable in the system catalog."""
from pathlib import Path
import json
import os
import subprocess
import sys

import pytest
from PyQt6.QtGui import (
    QFontDatabase,
    QRawFont,
)

from krok_helper.subtitle_render.engine.text.font_resource import snapshot_raw_font


@pytest.mark.skipif(os.name != "nt", reason="Windows font resources")
@pytest.mark.parametrize("filename", ["arial.ttf", "meiryo.ttc", "bahnschrift.ttf"])
def test_snapshot_preserves_face_tables(qapp, filename):
    path = Path(os.environ["WINDIR"]) / "Fonts" / filename
    if not path.is_file():
        pytest.skip("font unavailable")
    raw = QRawFont(str(path), 64)
    if not raw.isValid():
        pytest.skip("Qt cannot load font directly")
    snapshot = snapshot_raw_font(raw, ("roundtrip", filename))
    restored = QRawFont(snapshot, 64)
    assert restored.isValid()
    for tag in ("cmap", "glyf", "loca", "CFF ", "fvar", "gvar", "hmtx"):
        assert bytes(restored.fontTable(tag)) == bytes(raw.fontTable(tag)), tag
    assert list(restored.glyphIndexesForString("Ag")) == list(raw.glyphIndexesForString("Ag"))


@pytest.mark.parametrize("tag,minimum", [("head", 54), ("cmap", 4), ("maxp", 6), ("hhea", 36)])
def test_snapshot_rejects_truncated_required_tables(tag, minimum):
    class Raw:
        def isValid(self):
            return True

        def fontTable(self, name):
            sizes = {"head": 54, "cmap": 4, "maxp": 6, "hhea": 36}
            size = minimum - 1 if name == tag else sizes.get(name, 0)
            return b"x" * size

    with pytest.raises(ValueError, match=tag):
        snapshot_raw_font(Raw(), ("truncated", tag))


def test_registry_change_invalidates_capabilities_and_resource_mappings(qapp):
    from krok_helper.subtitle_render.engine.text import font_capabilities as caps
    from krok_helper.subtitle_render.engine.text import font_resource as resources
    generation = caps.capabilities_generation()
    caps._CACHE["removed-font-probe"] = None
    resources._CACHE[("removed-font-probe",)] = "unused.otf"
    resources._PHYSICAL_CACHE[b"removed-font-probe"] = "unused.otf"
    qapp.fontDatabaseChanged.emit()
    assert caps.capabilities_generation() > generation
    assert "removed-font-probe" not in caps._CACHE
    assert not resources._CACHE
    assert not resources._PHYSICAL_CACHE


@pytest.mark.skipif(os.name != "nt", reason="Windows font resources")
def test_failed_font_resource_is_not_retried_until_registry_changes(qapp, monkeypatch, request):
    from krok_helper.subtitle_render.engine.text import font_weight as weights
    from krok_helper.subtitle_render.engine.text import font_resource as resources
    font_id = QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / "arial.ttf"))
    assert font_id >= 0
    request.addfinalizer(lambda: QFontDatabase.removeApplicationFont(font_id))
    weights.clear_font_weight_cache()
    calls = []
    original_snapshot = resources.snapshot_raw_font

    def fail(raw, key):
        calls.append(key)
        raise OSError("injected write failure")

    monkeypatch.setattr(resources, "snapshot_raw_font", fail)
    for _ in range(3):
        with pytest.raises(ValueError, match="Arial.*资源加载失败"):
            weights.resolve_font_instance("Arial", 400)
    assert len(calls) == 1
    qapp.fontDatabaseChanged.emit()
    with pytest.raises(ValueError, match="Arial.*资源加载失败"):
        weights.resolve_font_instance("Arial", 400)
    assert len(calls) == 2
    weights.clear_font_weight_cache()
    monkeypatch.setattr(resources, "snapshot_raw_font", original_snapshot)
    recovered = weights.resolve_font_instance("Arial", 400)
    assert Path(recovered.resource_path).is_file()


def test_snapshot_identity_includes_outlines_not_only_metadata():
    from krok_helper.subtitle_render.engine.text import font_resource as resources
    resources.clear_resource_cache()
    class Raw:
        def __init__(self, outline):
            self.outline = outline
        def isValid(self):
            return True
        def fontTable(self, tag):
            sizes = {"head": 54, "cmap": 4, "maxp": 6, "hhea": 36}
            return self.outline if tag == "glyf" else b"x" * sizes.get(tag, 0)
    first = snapshot_raw_font(Raw(b"first outline"), ("identity", 1))
    second = snapshot_raw_font(Raw(b"other outline"), ("identity", 2))
    same = snapshot_raw_font(Raw(b"first outline"), ("identity", 3))
    assert first != second
    assert same == first
    resources.clear_resource_cache()


def test_snapshot_uses_local_cache_dir_and_rematerializes_after_external_delete(qapp, monkeypatch, tmp_path):
    from skia_text_fixture import make_font
    from krok_helper.app_paths import CACHE_DIR_ENV
    from krok_helper.subtitle_render.engine.text import font_resource as resources
    from krok_helper.subtitle_render.engine.text import font_weight as weights

    cache_root = tmp_path / "local-cache"
    monkeypatch.setenv(CACHE_DIR_ENV, str(cache_root))
    family = "LinK Cache Recovery Probe"
    font_path = make_font(tmp_path / "probe.ttf", family=family)
    font_id = QFontDatabase.addApplicationFont(str(font_path))
    assert font_id >= 0
    try:
        weights.clear_font_weight_cache()
        resources.clear_resource_cache()

        first = weights.resolve_font_instance(family, 400)
        assert first.resource_path
        snapshot_path = Path(first.resource_path)
        assert snapshot_path.is_file()
        assert snapshot_path.parent == cache_root / "font-resources"

        # Simulate an external cleaner deleting the snapshot while caches stay warm.
        snapshot_path.unlink()
        assert not snapshot_path.exists()

        recovered = weights.resolve_font_instance(family, 400)
        assert recovered.resource_path == first.resource_path
        assert Path(recovered.resource_path).is_file()
    finally:
        QFontDatabase.removeApplicationFont(font_id)
        weights.clear_font_weight_cache()
        resources.clear_resource_cache()


@pytest.mark.skipif(os.name != "nt", reason="Windows fallback font resources")
def test_prewarm_fallback_rematerializes_deleted_snapshot(tmp_path):
    root = Path(__file__).resolve().parent.parent
    cache_root = tmp_path / "fallback-cache"
    script = f"""
import json
from pathlib import Path
from PyQt6.QtWidgets import QApplication
app = QApplication([])
from krok_helper.subtitle_render.engine.text import font_fallback, font_resource
font_fallback.clear_font_caches()
font_resource.clear_resource_cache()
font_fallback.prewarm_fallback("Arial", 400, False, ["한"])
first = font_fallback.lookup_fallback_instance("Arial", 400, False, "한")
assert first is not None and first.resource_path
snapshot = Path(first.resource_path)
assert snapshot.is_file()
snapshot.unlink()
assert not snapshot.exists()
# Without clearing caches or bumping font generation, re-prewarming must recreate the file.
font_fallback.prewarm_fallback("Arial", 400, False, ["한"])
restored = font_fallback.lookup_fallback_instance("Arial", 400, False, "한")
assert restored is not None and restored.resource_path
print(json.dumps({{"path": restored.resource_path, "exists": Path(restored.resource_path).is_file()}}))
"""
    env = dict(
        os.environ,
        QT_QPA_PLATFORM="windows",
        PYTHONPATH=str(root),
        PYTHONIOENCODING="utf-8",
        KARAOKE_STUDIO_CACHE_DIR=str(cache_root),
    )
    completed = subprocess.run([sys.executable, "-c", script], cwd=root, env=env, capture_output=True, timeout=60)
    stdout = completed.stdout.decode("utf-8", errors="replace")
    assert completed.returncode == 0, stdout + completed.stderr.decode("utf-8", errors="replace")
    payload = json.loads(stdout.strip().splitlines()[-1])
    assert payload["exists"]
    assert Path(payload["path"]).parent == cache_root / "font-resources"


def test_ensure_unicode_cmap_synthesizes_bmp_subtable_from_shift_jis():
    import struct
    from krok_helper.subtitle_render.engine.text.font_resource import (
        _build_cmap_format4,
        _ensure_unicode_cmap,
        _parse_cmap_format4,
    )

    # Build a legacy Shift-JIS-only cmap table: platform 3, encoding 2 (Shift-JIS).
    sjis_map = {
        ord(" "): 3,
        ord("A"): 36,
        int.from_bytes("あ".encode("cp932"), "big"): 120,
        int.from_bytes("桜".encode("cp932"), "big"): 512,
    }
    subtable = _build_cmap_format4(sjis_map)
    header = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 2, 12)
    sjis_cmap = header + subtable

    tables = {"cmap": sjis_cmap}
    _ensure_unicode_cmap(tables)
    patched = tables["cmap"]
    assert patched != sjis_cmap
    version, num_tables = struct.unpack_from(">HH", patched, 0)
    assert version == 0 and num_tables == 2
    records = [
        struct.unpack_from(">HHI", patched, 4 + i * 8)
        for i in range(num_tables)
    ]
    unicode_offsets = [off for pid, eid, off in records if pid == 3 and eid == 1]
    assert len(unicode_offsets) == 1
    unicode_map = _parse_cmap_format4(patched[unicode_offsets[0]:])
    assert unicode_map[ord(" ")] == 3
    assert unicode_map[ord("A")] == 36
    assert unicode_map[ord("あ")] == 120
    assert unicode_map[ord("桜")] == 512
    # Already-Unicode cmap must be left unchanged.
    already = {"cmap": patched}
    _ensure_unicode_cmap(already)
    assert already["cmap"] == patched


def test_cluster_covered_checks_combining_marks_spaces_and_nfc():
    from krok_helper.subtitle_render.engine.text.font_fallback import cluster_covered

    class FakeRawFont:
        def __init__(self, covered: set[str]):
            self._covered = covered

        def glyphIndexesForString(self, text: str):
            return [1 if ch in self._covered else 0 for ch in text]

    # Missing IPA tie bar (U+0361, category Mn) must fail coverage.
    no_tie = FakeRawFont({"t", "s", "ɪ"})
    assert not cluster_covered(no_tie, "t\u0361s")
    assert not cluster_covered(no_tie, "ɪ\u032f")
    with_tie = FakeRawFont({"t", "s", "\u0361"})
    assert cluster_covered(with_tie, "t\u0361s")

    # Missing space glyph (Marlett-style symbol fonts) must fail coverage.
    no_space = FakeRawFont({"A"})
    assert not cluster_covered(no_space, " ")
    assert cluster_covered(FakeRawFont({" "}), " ")

    # NFC precomposed Latin (e + U+0301 -> é) succeeds if é is covered.
    nfc_only = FakeRawFont({"e", "\u00e9"})
    assert cluster_covered(nfc_only, "e\u0301")

    # Kana voicing mark U+3099 must NOT be hidden via NFC composition.
    kana_precomposed = FakeRawFont({"か", "が"})
    assert not cluster_covered(kana_precomposed, "か\u3099")
