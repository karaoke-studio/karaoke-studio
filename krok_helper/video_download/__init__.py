from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .video_download_page import VideoDownloadPage

__all__ = ["VideoDownloadPage"]


def __getattr__(name: str):
    # Lazy: krok_helper.settings imports the light download_task submodule
    # before the startup splash, and an eager page import here pulled the
    # whole widget stack (qfluentwidgets, numpy, requests) in with it.
    if name == "VideoDownloadPage":
        from .video_download_page import VideoDownloadPage

        return VideoDownloadPage
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
