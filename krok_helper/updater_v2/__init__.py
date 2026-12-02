"""Updater v2: signed manifests, HDiffPatch chain updates and in-place install.

The legacy part-based updater remains the fallback path.  This package is
deliberately import-light (stdlib + hdiffpatch) so it can be bundled into the
standalone Windows/Linux Updater without pulling the application in.
"""

from __future__ import annotations

from .manifest import MAX_CHAIN_VERSIONS, SCHEMA

__all__ = ["SCHEMA", "MAX_CHAIN_VERSIONS"]
