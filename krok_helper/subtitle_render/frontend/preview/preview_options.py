"""Environment switches for the subtitle preview."""

from __future__ import annotations

import os


def env_enabled(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def gpu_preview_enabled() -> bool:
    """Skia preview targets the GPU unless ``KROK_SUBTITLE_GPU_PREVIEW`` turns it off."""
    return env_enabled("KROK_SUBTITLE_GPU_PREVIEW", "1")
