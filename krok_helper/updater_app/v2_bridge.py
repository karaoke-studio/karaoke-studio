"""Adapt a signed v2 manifest to SUG's part-based ``run()`` loop.

The standalone Updater still executes SUG's ``updater_app.main.run()``, whose
control flow is part-based: it reads a manifest, diffs ``parts`` against
``.installed_manifest.json`` and calls ``run_incremental`` only when a part
changed.  v2 has no parts, so this bridge exposes exactly one pseudo-part
``"v2"`` whose sha256 is the signed manifest's raw digest:

* SUG reports "already up to date" when the local manifest records the same
  manifest bytes (``updater_v2.install.write_local_manifests`` writes that
  legacy-shaped file for this comparison);
* SUG calls ``run_incremental`` (overridden by the workbench to the v2 chain
  runner) when the signed manifest changed.

``Discovery`` is carried under the private ``_v2`` key for the runner;
``_url_prefix``/``_source_id`` let it try the discovered mirror first.
"""

from __future__ import annotations

from typing import Any

from krok_helper.updater_v2.discovery import Discovery
from krok_helper.updater_v2.hashing import sha256_bytes


def legacy_stub(discovery: Discovery) -> dict[str, Any]:
    """Return the part-shaped manifest consumed by SUG's ``run()``."""
    manifest = discovery.manifest
    return {
        "schema": 1,
        "version": manifest.version,
        "parts": {
            "v2": {
                "asset": discovery.manifest_asset,
                "sha256": sha256_bytes(discovery.raw),
                "size": len(discovery.raw),
                "targets": [],
            }
        },
        "full": {
            "asset": manifest.full.asset,
            "sha256": manifest.full.sha256,
            "size": manifest.full.size,
        },
        "_v2": discovery,
        "_url_prefix": discovery.prefix,
        "_source_id": discovery.source_id,
    }


__all__ = ["legacy_stub"]
