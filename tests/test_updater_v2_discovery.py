"""V2 manifest discovery and the standalone-updater integration hook."""

from __future__ import annotations

import functools
import http.server
import logging
import threading

import pytest

from krok_helper.updater_v2 import discovery as D
from tests.updater_v2_fixtures import (
    build_release,
    key_env,
    keypair,
    make_app,
    make_full_zip,
    write_legacy_manifest,
)


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        return


@pytest.fixture()
def served(tmp_path, monkeypatch):
    seed, public = keypair()
    key_env(seed, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    prev = dist / "prev"
    prev.mkdir()
    old = make_app(tmp_path / "old", "old")
    make_full_zip(old, prev / "KaraokeStudio-windows.zip")
    write_legacy_manifest(prev, "4.5.1")
    new = make_app(tmp_path / "new", "new")
    make_full_zip(new, dist / "KaraokeStudio-windows.zip")
    assert build_release(dist=dist, prev_dir=prev, app=new, version="4.5.2",
                         prev_tag="v4.5.1", monkeypatch=monkeypatch) == 0
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Handler, directory=str(dist)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        yield dist, base
    finally:
        server.shutdown()
        server.server_close()


def _args(base: str):
    class Args:
        pass

    args = Args()
    args.asset_name = "KaraokeStudio-windows.zip"
    args.target_tag = "v4.5.2"
    args.urls = [("local", base + "/KaraokeStudio-windows.zip")]
    args.proxy_url = ""
    return args


def test_discover_returns_signed_manifest_and_stub(served) -> None:
    _dist, base = served
    found = D.discover(_args(base), logging.getLogger("t"))
    assert found.manifest.version == "4.5.2"
    stub = D.legacy_stub(found)
    assert stub["schema"] == 1
    assert stub["_v2"] is found
    assert stub["parts"]["v2"]["sha256"]


def test_missing_manifest_is_not_found(served, tmp_path) -> None:
    _dist, base = served
    args = _args(base)
    args.target_tag = "v0.0.1"
    args.urls = [("local", base + "/missing/KaraokeStudio-windows.zip")]
    with pytest.raises(D.DiscoveryError, match="not_found"):
        D.discover(args, logging.getLogger("t"))


def test_bad_signature_is_untrusted(served) -> None:
    dist, base = served
    sig_path = dist / "KaraokeStudio-windows-v2.json.sig"
    sig_path.write_text("AAAA\n", encoding="ascii")
    with pytest.raises(D.DiscoveryError, match="签名"):
        D.discover(_args(base), logging.getLogger("t"))


def test_workbench_hook_full_fallbacks_on_untrusted_v2(served, monkeypatch) -> None:
    from krok_helper.updater_app import main as standalone

    dist, base = served
    (dist / "KaraokeStudio-windows-v2.json.sig").write_text("AAAA\n", encoding="ascii")
    args = _args(base)
    monkeypatch.setattr(standalone, "_original_try_fetch_manifest", lambda *a: pytest.fail("legacy must not run"))
    monkeypatch.delenv(D.FULL_ONLY_TAG_ENV, raising=False)
    assert standalone._try_fetch_manifest_workbench(args, logging.getLogger("t")) is None
    import os

    assert os.environ.get(D.FULL_ONLY_TAG_ENV) == "v4.5.2"
