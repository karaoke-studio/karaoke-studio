"""Packaging contract for the standalone Updater (without running PyInstaller)."""

from __future__ import annotations

from krok_helper.updater_app import build_updater


def test_updater_build_collects_hdiffpatch_and_excludes_heavy_app_deps() -> None:
    args = build_updater.pyinstaller_args()
    joined = "\n".join(args)
    assert "--hidden-import=hdiffpatch" in joined
    assert "--hidden-import=hdiffpatch._c_extension" in joined
    assert "--collect-all=hdiffpatch" not in joined
    assert "--exclude-module=torch" in joined
    assert "--exclude-module=yt_dlp" in joined
