"""字幕视频渲染模块（工作流第 5 步）。

对标 NicoKaraMaker3 等效功能：把带逐字时间戳的歌词渲染成卡拉ok高亮动画字幕视频。

双模式：
- standalone：``python -m krok_helper.subtitle_render`` 单独跑
- embedded：通过 :meth:`SubtitleRenderWindow.for_embedding` 嵌入工作台第 5 步

设计文档：``C:/Users/18007/.claude/plans/ok-ok-main-bug-merge-merge-main-nicokar-toasty-blum.md``。
"""

import sys
from typing import TYPE_CHECKING, Any

from krok_helper.subtitle_render.contracts import (
    SubtitleProjectState,
    SubtitleRenderPage,
    SubtitleRenderSettingsProvider,
)
from krok_helper.subtitle_render.domain import background as background
from krok_helper.subtitle_render.domain import models as models
from krok_helper.subtitle_render.domain import paint as paint
from krok_helper.subtitle_render.domain import timing as timing

# Preserve the original public module paths while keeping their implementations
# in the domain package. Existing plugins and automation scripts may still use
# imports such as ``import krok_helper.subtitle_render.models``.
for _module in (background, models, paint, timing):
    sys.modules[f"{__name__}.{_module.__name__.rpartition('.')[2]}"] = _module

if TYPE_CHECKING:
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow

__all__ = [
    "SubtitleProjectState",
    "SubtitleRenderPage",
    "SubtitleRenderSettingsProvider",
    "SubtitleRenderWindow",
    "background",
    "create_embedded_subtitle_render",
    "preload_subtitle_dependencies",
    "prepare_embedded_subtitle_render",
    "models",
    "paint",
    "timing",
]


def create_embedded_subtitle_render(
    parent: Any = None,
    settings_provider: SubtitleRenderSettingsProvider | None = None,
    workflow_context: Any = None,
) -> SubtitleRenderPage:
    """Create the workbench page without exposing its concrete widget class."""

    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow

    return SubtitleRenderWindow.for_embedding(
        parent=parent,
        settings_provider=settings_provider,
        workflow_context=workflow_context,
    )


def preload_subtitle_dependencies():
    """Split independent window imports across GUI turns while fonts are scanned."""
    from krok_helper.subtitle_render.sources import loader  # noqa: F401
    yield
    from krok_helper.subtitle_render.native import skia_thumbnails  # noqa: F401
    yield
    from krok_helper.subtitle_render.frontend.properties import property_panel  # noqa: F401
    yield
    from krok_helper.subtitle_render.engine.export import render_job  # noqa: F401
    yield
    from krok_helper.subtitle_render.frontend.preview import workspace  # noqa: F401
    yield
    from krok_helper.subtitle_render.frontend.workflow import export_controller  # noqa: F401
    yield


def prepare_embedded_subtitle_render(parent, settings_provider, workflow_context, *, background=False):
    """Build the page in resumable GUI-thread steps. Closing the iterator cancels it."""
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
    yield
    prepared = None
    if background:
        prepared = yield from SubtitleRenderWindow.prepare_preferences(settings_provider)
    page = SubtitleRenderWindow(
        parent=parent, embedded=True, settings_provider=settings_provider,
        workflow_context=workflow_context, defer_layout=True, prepared_preferences=prepared,
    )
    try:
        yield
        yield from page.prepare_layout(defer_editors=background)
    except BaseException:
        page.shutdown_for_host_exit()
        page.deleteLater()
        raise
    return page


def __getattr__(name: str) -> Any:
    """Keep pure model/engine imports independent from the Qt frontend."""

    if name == "SubtitleRenderWindow":
        from krok_helper.subtitle_render.frontend.main_window import (
            SubtitleRenderWindow,
        )

        return SubtitleRenderWindow
    raise AttributeError(name)
