"""Persistence adapter for the subtitle-render settings namespace."""

from __future__ import annotations

from krok_helper.settings import (
    read_app_settings_namespace,
    settings_io_transaction,
    write_app_settings_namespace,
)
from krok_helper.subtitle_render.contracts import SubtitleRenderSettingsProvider


class SubtitleRenderSettingsStore:
    """Read and replace the module namespace through one stable boundary."""

    def __init__(
        self,
        provider: SubtitleRenderSettingsProvider | None = None,
    ) -> None:
        self._provider = provider

    def load(self) -> dict:
        if self._provider is not None and hasattr(self._provider, "load"):
            loaded = self._provider.load()
        else:
            # Only this namespace is needed: skip building the whole AppSettings
            # and its baseline copy (startup reads this a handful of times).
            loaded = read_app_settings_namespace("subtitle_render")
        return dict(loaded) if isinstance(loaded, dict) else {}

    def save(self, data: dict) -> None:
        if self._provider is not None and hasattr(self._provider, "save"):
            self._provider.save(data)
            return
        # 命名空间级写：不再整读整写（旧链路 save 内部还要再 load 一次
        # AppSettings，是停手防抖后 GUI 卡顿的主体之一）。语义与旧的
        # 「load → 只改本命名空间 → save(merge_module_namespaces=False)」
        # 等价——那次 load 的基线就是盘上内容，合并后其余字段全部原样。
        write_app_settings_namespace("subtitle_render", data)

    def update_field(self, key, update):
        """Merge a small field into the latest preferences in one transaction."""
        from copy import deepcopy
        backend = self.background_backend()
        target = backend or self
        with target.transaction():
            data = target.load()
            updated = update(data.get(key))
            if data.get(key) != updated:
                data[key] = updated
                target.save(data)
        accept = getattr(self._provider, "accept_background_preferences", None)
        if backend is not None and callable(accept):
            accept(data, deepcopy(data))
        return updated

    def transaction(self):
        from contextlib import nullcontext
        return settings_io_transaction() if self._provider is None else nullcontext()

    def background_backend(self):
        if self._provider is None:
            return _NamespaceBackend()
        factory = getattr(self._provider, 'background_backend', None)
        return factory() if callable(factory) else None

    def accept_background_result(self, result):
        accept = getattr(self._provider, 'accept_background_preferences', None)
        if callable(accept):
            accept(result.host_data, result.host_baseline)


class _NamespaceBackend:
    """File-only worker port; it holds no widgets or shared host settings."""
    def __init__(self, *, isolate_projection=False):
        self.isolate_projection = isolate_projection

    def transaction(self):
        return settings_io_transaction()

    def load(self):
        return read_app_settings_namespace('subtitle_render')

    def save(self, data):
        write_app_settings_namespace('subtitle_render', data)
