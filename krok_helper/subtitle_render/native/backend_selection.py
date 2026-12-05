"""Locate the Skia subtitle sidecar, independent of process wrappers.

Skia is the only subtitle renderer: the Direct2D and Painter paths were
removed in stage 4 of the legacy renderer retirement (2026-12-05).
"""
import os
from pathlib import Path
import platform
import sys


def _skia_executable_name() -> str:
    return 'krok_skia_subtitle_renderer' + ('.exe' if sys.platform == 'win32' else '')


def _repository_root() -> Path:
    # krok_helper/subtitle_render/native/backend_selection.py -> repo root
    return Path(__file__).resolve().parents[3]


def bundled_skia_sidecar_present() -> bool:
    if not getattr(sys, 'frozen', False):
        return False
    return (Path(sys.executable).resolve().parent / _skia_executable_name()).is_file()


def skia_sidecar_available() -> bool:
    """Return True when a packaged or locally built Skia sidecar can be found."""
    name = _skia_executable_name()
    override = os.environ.get('KROK_SUBTITLE_SKIA_RENDERER', '').strip()
    if override:
        return Path(override).is_file()
    if getattr(sys, 'frozen', False):
        return (Path(sys.executable).resolve().parent / name).is_file()
    system = 'windows' if sys.platform == 'win32' else 'macos' if sys.platform == 'darwin' else 'linux'
    arch = 'arm64' if platform.machine().lower() in {'arm64', 'aarch64'} else 'x64'
    api = 'metal' if sys.platform == 'darwin' else 'vulkan'
    cache_root = Path.home() / '.cache/krok-helper/skia-deps/native'
    candidates = (
        Path(sys.executable).resolve().parent / name,
        _repository_root() / 'build/skia-deps/native' / f'{system}-{arch}-{api}' / name,
        cache_root / f'{system}-{arch}-{api}' / name,
        cache_root / f'{system}-{arch}-raster' / name,
    )
    return any(candidate.is_file() for candidate in candidates)


def skia_direct_preview_requested() -> bool:
    return os.environ.get('KROK_SUBTITLE_SKIA_DIRECT_PREVIEW', '1') == '1'
