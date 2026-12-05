"""Environment switches for the subtitle preview that do not depend on a backend.

``KROK_SUBTITLE_ASYNC_PREVIEW`` keeps subtitle rendering off the GUI thread and
``KROK_SUBTITLE_GPU_PREVIEW`` chooses the GPU target; both apply to Skia as
well as to the legacy renderers, so they live outside :mod:`.preview_async`.
"""

from __future__ import annotations

import os

from krok_helper.subtitle_render.native.backend_selection import skia_requested


def env_enabled(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def async_preview_enabled() -> bool:
    return env_enabled("KROK_SUBTITLE_ASYNC_PREVIEW", "1")


def gpu_preview_default_enabled() -> bool:
    """Enable GPU preview by default only for interactive Windows sessions."""
    if skia_requested():
        return True
    qpa_platform = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
    return os.name == "nt" and qpa_platform not in {"offscreen", "minimal"}


def gpu_preview_supported(*, use_skia_backend: bool | None = None) -> bool:
    """Whether this platform has a selected GPU subtitle backend.

    MPS/MLX inference support does not supply the Windows Direct2D renderer.
    Explicit source-only Skia opt-in keeps its own capability/fallback checks.
    """
    return os.name == "nt" or skia_requested(use_skia_backend)


def gpu_preview_enabled() -> bool:
    """Enable GPU preview by default on Windows (direct present or G5 fallback)."""
    default = "1" if gpu_preview_default_enabled() else "0"
    return gpu_preview_supported() and env_enabled("KROK_SUBTITLE_GPU_PREVIEW", default)
