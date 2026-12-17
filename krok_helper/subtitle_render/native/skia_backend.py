"""Skia target selection (GPU / Raster) and the Skia sidecar handshake."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import os
import time
import subprocess
from typing import Any
from krok_helper.messages import SourceMessage
from .sidecar import (
    NativeRendererError,
    NativeRendererExitError,
    NativeRendererLaunchError,
    NativeRendererStallError,
    NativeRendererTimeoutError,
    heartbeat_lease_s,
    sidecar_diagnostic,
)
from .skia_process import SkiaSidecarProcess, resolve_skia_renderer_path
from .skia_ipc import OwnedPosixRings
from .skia_text import SkiaTextMetricsSession
from krok_helper.subtitle_render.engine.layout.plan.skia_cache import SkiaLayoutCache
from .skia_incremental import SkiaSceneCompiler

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SkiaSelection:
    target: str = "gpu"
    fallback: str = "raster"
    require_hardware: bool = True

    def __post_init__(self) -> None:
        if self.target not in {"gpu", "raster"} or self.fallback not in {"none", "raster"}:
            raise ValueError(SourceMessage("无效的 Skia 执行目标或回退策略"))

    @classmethod
    def from_environment(cls, *, gpu_enabled: bool = True) -> SkiaSelection:
        return cls(
            os.environ.get("KROK_SUBTITLE_SKIA_TARGET", "gpu") if gpu_enabled else "raster",
            os.environ.get("KROK_SUBTITLE_SKIA_FALLBACK", "raster"),
            os.environ.get("KROK_SUBTITLE_SKIA_REQUIRE_HARDWARE", "1") != "0",
        )


class SkiaGpuDeviceError(NativeRendererError):
    def __init__(self, message: str, *, raster_allowed: bool):
        super().__init__(message)
        self.raster_allowed = raster_allowed


class SkiaSceneUnsupportedError(NativeRendererError):
    """Skia could not configure this project even after omitting unsupported elements."""


def is_scene_rejection(error: BaseException) -> bool:
    """True when Skia rejected the scene's content, not when the sidecar or a font failed."""
    from .skia_fonts import SkiaFontNotPreparedError, SkiaFontResourceMissingError

    if isinstance(error, (ValueError, NotImplementedError)):
        return True
    return isinstance(error, NativeRendererError) and not isinstance(error, (
        SkiaGpuDeviceError, NativeRendererLaunchError, NativeRendererTimeoutError, NativeRendererExitError,
        NativeRendererStallError, SkiaFontNotPreparedError, SkiaFontResourceMissingError))


class SkiaRendererProcess(SkiaSidecarProcess):
    def __init__(self, executable_path=None, *, selection: SkiaSelection | None = None, on_backend_info=None,
                 omit_unsupported: bool | None = None, **kwargs) -> None:
        from krok_helper.subtitle_render.engine.render.skia_omission import OMIT_UNSUPPORTED_BY_DEFAULT

        self.omit_unsupported = OMIT_UNSUPPORTED_BY_DEFAULT if omit_unsupported is None else omit_unsupported
        # What the last configure left out because Skia cannot draw it (only with omit_unsupported).
        self.omitted: tuple[SourceMessage, ...] = ()
        self._posix_rings = OwnedPosixRings()
        super().__init__(executable_path, **kwargs)
        self._metrics_session = SkiaTextMetricsSession(self.executable_path)
        self._layout_cache = SkiaLayoutCache()
        self._compiler = SkiaSceneCompiler()
        self.selection = selection or SkiaSelection.from_environment()
        self.skia_info: dict[str, Any] = {}
        self.export_viewport: dict[str, int | bool] | None = None
        self._on_backend_info = on_backend_info or logging.getLogger(__name__).info

    def start(self) -> dict[str, Any]:
        if self.is_running:
            return {"ok": True, "event": "already_running"}
        # Native geometry belongs to one process, even if the CPU metrics
        # connection survived an unexpected renderer exit.
        self._compiler.clear()
        if self._metrics_session.closed:
            self._metrics_session = SkiaTextMetricsSession(self.executable_path)
            self._layout_cache = SkiaLayoutCache()
        started_at = time.monotonic()
        ready = super().start()
        ready_ms = (time.monotonic() - started_at) * 1000.0
        select_started = time.monotonic()
        try:
            if "raster" not in ready.get("execution_targets", []):
                raise NativeRendererError(SourceMessage("Skia sidecar 未声明编译执行目标"))
            self._send({"cmd": "select_backend", "selection_version": 1, "backend": "skia",
                        "target": self.selection.target, "fallback": self.selection.fallback,
                        "require_hardware": self.selection.require_hardware})
            selected = self._expect_ok(self._read_until_event("backend_selected", timeout_s=self.gpu_configure_timeout_s))
            self.skia_info = selected.get("backend_info", {})
        except BaseException as exc:
            _log.error(
                "Skia select_backend 握手失败: pid=%s ready=%.0fms select_elapsed=%.0fms "
                "timeout=%.1fs selection=%s targets=%s executable=%s err_type=%s err=%s stderr_tail=%r",
                self.process_id,
                ready_ms,
                (time.monotonic() - select_started) * 1000.0,
                self.gpu_configure_timeout_s,
                self.selection,
                ready.get("execution_targets"),
                self.executable_path,
                type(exc).__name__,
                exc,
                self._stderr_excerpt(),
            )
            self.abort(reason="Skia handshake failed")
            raise
        info = self.skia_info
        _log.info(
            "Skia sidecar 启动完成: pid=%s ready=%.0fms select=%.0fms requested=%s/%s(hw=%s) "
            "actual=%s api=%s device=%s hardware=%s fallback_reason=%s executable=%s",
            self.process_id,
            ready_ms,
            (time.monotonic() - select_started) * 1000.0,
            self.selection.target,
            self.selection.fallback,
            self.selection.require_hardware,
            info.get("execution_target"),
            info.get("api"),
            info.get("adapter_name"),
            info.get("hardware"),
            info.get("fallback_reason") or "无",
            self.executable_path.name,
        )
        return ready

    def configure(self, track, style, *, progress=None, **kwargs):
        self.omitted = ()
        if not self.omit_unsupported:
            return self._configure_scene(track, style, progress=progress, **kwargs)
        from krok_helper.subtitle_render.engine.render.skia_omission import SceneInputs, run_with_omission

        extras = tuple(kwargs.pop("extra_tracks", None) or ())

        def attempt(inputs):
            return self._configure_scene(inputs.track, inputs.style, progress=progress,
                                         extra_tracks=list(inputs.extras), **kwargs)

        out, self.omitted = run_with_omission(SceneInputs(track, style, extras), attempt, is_scene_rejection)
        for notice in self.omitted:
            self._on_backend_info(notice)
        return out

    def _configure_scene(self, track, style, *, progress=None, **kwargs):
        from .skia_scene import _is_recoverable_skia_font_error, prepare_skia_scene_ir

        started_at = time.monotonic()
        missing_fallbacks: dict[str, str] = {}

        def _prepare(force_safe: bool, force_full=False) -> tuple[dict[str, Any], float]:
            prep_started = time.monotonic()
            try:
                built_ir = self._compiler.prepare(
                    track,
                    style,
                    full_compile=prepare_skia_scene_ir,
                    force_full=force_full or force_safe,
                    executable=self.executable_path,
                    missing_fallbacks=missing_fallbacks,
                    force_safe_fallback=force_safe,
                    metrics_session=self._metrics_session,
                    layout_cache=self._layout_cache,
                    **kwargs,
                )
            except (ValueError, NotImplementedError) as exc:
                _log.warning(
                    "Skia 场景构建判定不支持: pid=%s elapsed=%.0fms err=%s",
                    self.process_id,
                    (time.monotonic() - started_at) * 1000.0,
                    exc,
                )
                raise SkiaSceneUnsupportedError(SourceMessage("Skia 暂不支持当前工程：{exc}", exc=exc)) from exc
            except NativeRendererError as exc:
                _log.error(
                    "Skia 场景准备（含字体度量）失败: pid=%s elapsed=%.0fms err_type=%s err=%s",
                    self.process_id,
                    (time.monotonic() - started_at) * 1000.0,
                    type(exc).__name__,
                    exc,
                )
                raise
            return built_ir, (time.monotonic() - prep_started) * 1000.0

        def _rpc_configure(built_ir: dict[str, Any], prep_ms: float) -> tuple[dict[str, Any], float]:
            if progress is not None:
                progress()
            rpc_started = time.monotonic()
            request = {"cmd": "configure", "ir": built_ir}
            if kwargs.get("export_crop", False):
                request["export_crop"] = {"version": 1, "enabled": True}
            self._send(request)
            try:
                response = self._expect_ok(self._read_until_event(
                    "configured",
                    timeout_s=self.configure_timeout_s,
                    heartbeat_lease_s=heartbeat_lease_s(),
                ))
            except (
                SkiaGpuDeviceError,
                NativeRendererLaunchError,
                NativeRendererTimeoutError,
                NativeRendererExitError,
                NativeRendererStallError,
            ) as exc:
                _log.error(
                    "Skia configure RPC 运行失败: pid=%s prepare_ir=%.0fms configure_elapsed=%.0fms "
                    "timeout=%.1fs err_type=%s err=%s stderr_tail=%r",
                    self.process_id,
                    prep_ms,
                    (time.monotonic() - rpc_started) * 1000.0,
                    self.configure_timeout_s,
                    type(exc).__name__,
                    exc,
                    self._stderr_excerpt(),
                )
                raise
            except NativeRendererError:
                if not built_ir.get('skia_update'):
                    raise
                self._compiler.clear()
                retry, retry_ms = _prepare(False, force_full=True)
                built_ir.clear()
                built_ir.update(retry)
                return _rpc_configure(built_ir, retry_ms)
            return response, (time.monotonic() - rpc_started) * 1000.0

        ir, ir_ms = _prepare(False)
        try:
            out, cfg_ms = _rpc_configure(ir, ir_ms)
        except (
            SkiaGpuDeviceError,
            NativeRendererLaunchError,
            NativeRendererTimeoutError,
            NativeRendererExitError,
            NativeRendererStallError,
        ):
            raise
        except NativeRendererError as exc:
            if _is_recoverable_skia_font_error(exc):
                _log.warning(
                    "Skia configure 字体校验拒绝，尝试在 Skia 内部以安全系统字体重试: pid=%s err=%s",
                    self.process_id,
                    exc,
                )
                ir, ir_ms = _prepare(True)
                try:
                    out, cfg_ms = _rpc_configure(ir, ir_ms)
                except (
                    SkiaGpuDeviceError,
                    NativeRendererLaunchError,
                    NativeRendererTimeoutError,
                    NativeRendererExitError,
                    NativeRendererStallError,
                ):
                    raise
                except NativeRendererError as retry_exc:
                    _log.warning(
                        "Skia configure 安全字体重试仍拒绝当前工程: pid=%s err=%s",
                        self.process_id,
                        retry_exc,
                    )
                    raise SkiaSceneUnsupportedError(SourceMessage("Skia 无法配置当前工程：{exc}", exc=retry_exc)) from retry_exc
            else:
                _log.warning(
                    "Skia configure 拒绝当前工程: pid=%s prepare_ir=%.0fms elapsed=%.0fms err=%s",
                    self.process_id,
                    ir_ms,
                    (time.monotonic() - started_at) * 1000.0,
                    exc,
                )
                raise SkiaSceneUnsupportedError(SourceMessage("Skia 无法配置当前工程：{exc}", exc=exc)) from exc
        if not ir.get('skia_update') and out.get('metrics_identity') != ir['skia_layout']['metrics_identity']:
            raise NativeRendererError(SourceMessage('Skia 场景未确认规范度量快照'))
        if ir.get('skia_resource_id') != out.get('skia_resource_id'):
            raise NativeRendererError(SourceMessage('Skia 场景未确认几何资源'))
        self._compiler.accept(ir.get('skia_resource_id'))
        viewport = out.get("export_viewport")
        if viewport is not None:
            try:
                top = int(viewport["top"])
                viewport_width = int(viewport["width"])
                viewport_height = int(viewport["height"])
                logical_width = int(out["width"])
                logical_height = int(out["height"])
            except (KeyError, TypeError, ValueError) as exc:
                raise NativeRendererError(SourceMessage("Skia 导出裁剪响应无效")) from exc
            if (
                viewport_width != logical_width
                or top < 0
                or viewport_height <= 0
                or top + viewport_height != logical_height
                or bool(viewport.get("cropped")) != (top > 0)
            ):
                raise NativeRendererError(SourceMessage("Skia 导出裁剪尺寸关系无效"))
            out["export_viewport"] = {
                "top": top,
                "width": viewport_width,
                "height": viewport_height,
                "cropped": top > 0,
            }
        self.export_viewport = out.get("export_viewport")
        self.skia_info = out.get("backend_info", {})
        info = self.skia_info
        target = "GPU" if info.get("execution_target") == "gpu" else "Raster CPU"
        _log.info(
            "Skia 场景配置完成: pid=%s size=%sx%s dpr=%s prepare_ir=%.0fms configure=%.0fms total=%.0fms",
            self.process_id,
            kwargs.get("width"),
            kwargs.get("height"),
            kwargs.get("dpr", 1.0),
            ir_ms,
            cfg_ms,
            (time.monotonic() - started_at) * 1000.0,
        )
        fallback = info.get("fallback_reason")
        self._on_backend_info(SourceMessage(
            "Skia 字幕后端：{target}，API={api}，设备={device}，硬件={hardware}，回退原因={reason}",
            target=target, api=info.get("api"), device=info.get("adapter_name"),
            hardware=SourceMessage("是") if info.get("hardware") else SourceMessage("否"),
            reason=sidecar_diagnostic(fallback) if fallback else SourceMessage("无"),
        ))
        if missing_fallbacks:
            pairs = SourceMessage.join_parts("{left}、{right}", (
                SourceMessage("「{src}」→「{dst}」", src=src, dst=dst)
                for src, dst in sorted(missing_fallbacks.items())
            ))
            self._on_backend_info(SourceMessage(
                "Skia 字体回退：未找到工程字体，已自动回退使用系统字体（{pairs}）", pairs=pairs,
            ))
        return out

    def _expect_ok(self, response):
        if (not response.get('ok') and response.get('error_code') == 'skia_gpu_device'
                and self.skia_info.get('execution_target') == 'gpu'):
            raise SkiaGpuDeviceError(sidecar_diagnostic(str(response.get('error') or 'Skia GPU 设备故障')),
                                     raster_allowed=self.selection.fallback == 'raster')
        return super()._expect_ok(response)

    def read_event(self):
        event = super().read_event()
        if event.get('error_code') == 'skia_gpu_device':
            self._expect_ok(event)
        if event.get("event") == "frame_ready" and event.get("payload") == "shared_memory":
            declared = {"rgba8888": ("straight", "srgb"), "bgra8888_premultiplied": ("premultiplied", "srgb"),
                        "yuva420p": ("straight", "bt709_limited")}.get(event.get("pixel_format"))
            if (declared is None or (event.get("alpha_type"), event.get("color_space")) != declared
                    or event.get("origin") != "top_left"):
                raise NativeRendererError(SourceMessage("Skia 帧格式、alpha、方向或色彩空间与声明不符"))
        self._posix_rings.delivered(event, send=self._send, is_running=lambda: self.is_running)
        return event

    def _read_until_event(self, event, **kwargs):
        # The awaited event goes to the caller; events read past it wait in
        # the backlog and are released only when read_event hands them out.
        found = super()._read_until_event(event, **kwargs)
        self._posix_rings.delivered(found, send=self._send, is_running=lambda: self.is_running)
        return found

    def _read_response_or_none(self, *, timeout_s=None, waiting_for='protocol response'):
        deadline = time.monotonic()+self._resolved_timeout(timeout_s)
        while True:
            event = super()._read_response_or_none(timeout_s=max(deadline-time.monotonic(), 0), waiting_for=waiting_for)
            if event is None or not self._posix_rings.observe(event, send=self._send, is_running=lambda: self.is_running):
                return event

    def close(self):
        try: super().close()
        finally:
            self._metrics_session.close()
            self._layout_cache.clear()
            self._compiler.clear()
            self._posix_rings.cleanup()

    def abort(self, **kwargs):
        try:
            self._metrics_session.abort(**kwargs)
            super().abort(**kwargs)
            if self._process is not None:
                try: self._process.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired): pass
        finally:
            if not self.is_running: self._posix_rings.cleanup()
