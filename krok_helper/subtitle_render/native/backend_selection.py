"""Locate the Skia subtitle sidecar, independent of process wrappers.

Skia is the only subtitle renderer: the Direct2D and Painter paths were
removed in stage 4 of the legacy renderer retirement (2026-12-05).
"""
import logging
import os
from pathlib import Path
import struct
import sys

from krok_helper.process_arch import process_arch


_log = logging.getLogger(__name__)
_PE_ARCH = {0x8664: 'x64', 0xAA64: 'arm64'}


def _windows_binary_arch(path: Path) -> str | None:
    """Return the CPU architecture of a Windows program, None when unknown."""
    try:
        with path.open('rb') as stream:
            header = stream.read(64)
            if len(header) < 64 or header[:2] != b'MZ':
                return None
            stream.seek(struct.unpack_from('<I', header, 60)[0])
            signature = stream.read(6)
    except OSError:
        return None
    if len(signature) < 6 or signature[:4] != b'PE\0\0':
        return None
    return _PE_ARCH.get(struct.unpack_from('<H', signature, 4)[0])


def skia_renderer_override() -> Path | None:
    """Return the sidecar chosen by KROK_SUBTITLE_SKIA_RENDERER, if usable.

    The sidecar shares this process's Qt DLLs and its QML preview module is
    loaded in-process, so one built for another CPU cannot work. The variable
    may be set for a source checkout next to an installed ARM64 package.
    """
    value = os.environ.get('KROK_SUBTITLE_SKIA_RENDERER', '').strip()
    if not value:
        return None
    path = Path(value)
    if sys.platform == 'win32':
        arch = _windows_binary_arch(path)
        if arch is not None and arch != process_arch():
            _log.warning('忽略 KROK_SUBTITLE_SKIA_RENDERER：%s 是 %s，当前程序是 %s', path, arch, process_arch())
            return None
    return path


def _skia_executable_name() -> str:
    return 'krok_skia_subtitle_renderer' + ('.exe' if sys.platform == 'win32' else '')


def _repository_root() -> Path:
    # krok_helper/subtitle_render/native/backend_selection.py -> repo root
    return Path(__file__).resolve().parents[3]


def skia_sidecar_available() -> bool:
    """Return True when a packaged or locally built Skia sidecar can be found."""
    name = _skia_executable_name()
    override = skia_renderer_override()
    if override is not None:
        return override.is_file()
    if getattr(sys, 'frozen', False):
        return (Path(sys.executable).resolve().parent / name).is_file()
    system = 'windows' if sys.platform == 'win32' else 'macos' if sys.platform == 'darwin' else 'linux'
    arch = process_arch()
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
