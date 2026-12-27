"""Production PyMSS backend used by the audio-separation page."""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal, pyqtSlot

from krok_helper.messages import SourceMessage, exception_message

from krok_helper.app_paths import LEGACY_APP_NAMES, effective_app_name
from krok_helper.config import APP_NAME
from krok_helper.windows import hidden_subprocess_kwargs

from .audio_io import extract_audio_track, extract_result_stems, is_video_input, prepare_pcm
from .backend import (
    FLOW_EXISTING,
    FLOW_FULL,
    FLOW_REMAP_MSST,
    FLOW_REUSE_MSST,
    FLOW_UPGRADE,
    CatalogModel,
    ExternalModelCandidate,
    ResultFile,
    SeparationBackend,
    SeparationSnapshot,
    TaskProgress,
    TaskResult,
)
from .client import PyMSSClient
from .cache import IntermediateResultCache, cache_key, input_fingerprint
from .integration import (
    PYMSS_CPU_VARIANT,
    PYMSS_VERSION,
    TORCH_WHEELS,
    managed_runtime_variant,
    runtime_manifest_url,
)
from .msst import ExternalModelRegistry, scan_msst_models
from .presets import (
    SeparationStep,
    TASK_MODEL_OVERRIDES_KEY,
    TASK_PRESETS,
    effective_steps,
    task_override,
)
from .folder_import import match_tasks, scan_folder
from .local_import import build_local_candidate
from .local_models import scan_local_models
from .stems import choose_stem_for_task, parse_model_stems
from .runtime import (
    LEGACY_RUNTIME_DIR_NAME,
    RUNTIME_DIR_NAME,
    ManagedRuntimeInstaller,
    RuntimeStatus,
    RuntimeValidation,
    fetch_runtime_package,
    portable_base_dir,
    preflight_install_destination,
    relativize_install_dir,
    resolve_install_dir,
    resync_installed_manifest,
    validate_runtime,
)
from .pymss_service import BridgeServiceProcess
from .shared_stems import BatchStemStore, input_identity
from .studio_runtime import prepare_ai_python, prepared_ai_python, resolve_external_python
from .service import ManagedServiceProcess, build_server_command
from .states import (
    STAGE_DOWNLOAD,
    STAGE_ENCODE,
    STAGE_LOAD,
    STAGE_PREPARE,
    STAGE_SAVE,
    STAGE_SEPARATE,
    TASK_SPECS,
    ServiceState,
    TaskDependency,
    TaskType,
    format_size,
)


log = logging.getLogger(__name__)


class _ExternalModelLoadFailure(RuntimeError):
    def __init__(self, task: TaskType, error: Exception) -> None:
        super().__init__(exception_message(error))
        self.task = task


class _ExternalVersionMismatch(RuntimeError):
    pass


@dataclass
class _RuntimeRestore:
    install_dir: str
    recover: bool = False
    full: bool = False
    start_requested: bool = False
    cancelled: threading.Event = field(default_factory=threading.Event)


@dataclass
class _RestoredRuntime:
    install_dir: str
    saved_path: str
    validation: RuntimeValidation
    dependencies: dict[TaskType, TaskDependency]


class RealSeparationBackend(SeparationBackend):
    """Threaded adapter around the pinned PyMSS v2 HTTP server.

    The backend owns only services it starts. A URL supplied by the user is
    probed and used as-is, and is never stopped by Lin-K Lyrics.
    """

    _restoreFinished = pyqtSignal(object, object)

    def __init__(
        self,
        settings_ns: dict | None = None,
        save_settings=None,
        *,
        parent: QObject | None = None,
        executor: ThreadPoolExecutor | None = None,
        runtime_installer_factory=ManagedRuntimeInstaller,
        service_factory=BridgeServiceProcess,
        ffmpeg_dir: str = "",
    ) -> None:
        super().__init__(parent)
        self._settings = settings_ns if settings_ns is not None else {}
        self._save_settings = save_settings or (lambda: None)
        self._executor = executor or ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="pymss-backend"
        )
        self._owns_executor = executor is None
        self._runtime_installer_factory = runtime_installer_factory
        self._service_factory = service_factory
        self._ffmpeg_dir = str(ffmpeg_dir or "")
        # 视频输入的解复用结果：一个批次只抽一次，批次结束随临时目录一起清掉。
        self._demux_lock = threading.Lock()
        self._demux_dir: tempfile.TemporaryDirectory | None = None
        self._demuxed: tuple[str, Path] | None = None
        # 同一批里共用一个模型的任务只推理一次：顺带保存的输出轨按批次缓存。
        self._shared_stems = BatchStemStore("karaoke-shared-stems-")
        self._lock = threading.RLock()
        self._futures: set[Future] = set()
        self._detached_futures: set[Future] = set()
        self._shutdown_requested = False
        self._install_cancel = threading.Event()
        self._task_cancel = threading.Event()
        self._service_cancel = threading.Event()
        self._scan_cancel = threading.Event()
        self._service: ManagedServiceProcess | None = None
        self._client: PyMSSClient | None = None
        self._external_url = False
        self._external_api_key = ""
        self._existing_check_cache: tuple[tuple[str, str, str], PyMSSClient | None, str] | None = None
        self._scan_candidates: dict[str, ExternalModelCandidate] = {}
        self._task_context: dict[str, str] = {}
        #: 待执行的任务队列（不含正在跑的那个）。
        self._task_queue: list[TaskType] = []
        #: 是否处在一批队列中；单独调 request_task 时按「一项的批次」处理。
        self._queue_active = False
        self._progress = TaskProgress()
        self._health_future: Future | None = None
        self._runtime_check_future: Future | None = None
        #: 损坏仲裁（功能自检）专用取消事件——不复用 _install_cancel，
        #: 后者在 cleanup_incomplete/shutdown 后保持置位，会让仲裁误判为取消
        self._probe_cancel = threading.Event()
        self._restore: _RuntimeRestore | None = None
        self._restoreFinished.connect(self._finish_restore, Qt.ConnectionType.QueuedConnection)
        self.recent_logs: deque[str] = deque(maxlen=200)
        self._snap = SeparationSnapshot()
        self._restore_configuration()
        self._health_timer = QTimer(self)
        self._health_timer.setInterval(3000)
        self._health_timer.timeout.connect(self._schedule_health_check)
        self._health_timer.start()

    # ---- common state -------------------------------------------------
    def snapshot(self) -> SeparationSnapshot:
        with self._lock:
            return copy.deepcopy(self._snap)

    def log_directory(self) -> str:
        if self._snap.install_dir:
            return str(Path(self._snap.install_dir) / "logs")
        if str(self._settings.get("external_executable", "")).strip():
            return str(self._external_work_root() / "logs")
        return ""

    def _emit(self) -> None:
        if not self._shutdown_requested:
            self.snapshotChanged.emit(self.snapshot())

    def _set_state(self, state: ServiceState, *, error: str = "") -> None:
        with self._lock:
            self._snap.state = state
            self._snap.error = error
        self._emit()

    def _log(self, text: str) -> None:
        line = time.strftime("%H:%M:%S ") + text
        self.recent_logs.append(line)
        # 同时写进应用主日志：用户反馈时通常只发主日志，分离过程不能在那里缺席。
        log.info("音频分离：%s", text)
        if not self._shutdown_requested:
            self.logAppended.emit(text)

    def _persist(self) -> None:
        try:
            self._save_settings()
        except Exception as exc:
            self._log(f"保存 PyMSS 设置失败：{exc}")

    def _submit(
        self,
        operation,
        on_success=None,
        on_error=None,
        *,
        detached: bool = False,
    ) -> Future | None:
        if self._shutdown_requested:
            return None
        if detached:
            future = Future()

            def run_detached() -> None:
                if not future.set_running_or_notify_cancel():
                    return
                try:
                    future.set_result(operation())
                except BaseException as exc:
                    future.set_exception(exc)

            threading.Thread(
                target=run_detached,
                name="pymss-external-request",
                daemon=True,
            ).start()
        else:
            future = self._executor.submit(operation)
        with self._lock:
            self._futures.add(future)
            if detached:
                self._detached_futures.add(future)

        def finished(done: Future) -> None:
            with self._lock:
                self._futures.discard(done)
                self._detached_futures.discard(done)
            if self._shutdown_requested:
                return
            try:
                result = done.result()
            except InterruptedError as exc:
                if on_error is not None:
                    on_error(exc)
                else:
                    self._log(str(exc))
            except Exception as exc:  # surfaced to the UI state/signal
                if on_error is not None:
                    on_error(exc)
                else:
                    self._fail(exc)
            else:
                if on_success is not None:
                    try:
                        on_success(result)
                    except Exception as exc:
                        if on_error is not None:
                            on_error(exc)
                        else:
                            self._fail(exc)

        future.add_done_callback(finished)
        return future

    def _fail(self, error: Exception | str) -> None:
        message = exception_message(error) or type(error).__name__
        self._release_demux()
        self._log(f"操作失败：{message}")
        self._set_state(ServiceState.ERROR, error=message)
        # 有任务挂起时补发失败结果：否则 ERROR + pending 置位的组合
        # 会让等待 resultReady 的嵌入方（AI 打轴宿主）永久挂起
        self._report_pending_task_failure(message)

    def _restore_configuration(self) -> None:
        install_dir = resolve_install_dir(
            str(self._settings.get("install_dir", ""))
        )
        server_url = str(self._settings.get("external_server_url", "")).strip()
        executable = str(self._settings.get("external_executable", "")).strip()
        if install_dir:
            self._begin_restore(install_dir, recover=True)
            return
        if server_url:
            self._snap.state = ServiceState.EXTERNAL_OFFLINE
            self._snap.pymss_version = str(self._settings.get("expected_pymss_version", ""))
        elif executable:
            recorded = str(
                self._settings.get("probed_pymss_version")
                or self._settings.get("expected_pymss_version")
                or ""
            )
            self._snap.pymss_version = recorded
            self._snap.state = ServiceState.INSTALLED_STOPPED
        self._rebuild_dependencies()

    def _cancel_restore(self) -> None:
        with self._lock:
            if self._restore is not None:
                self._restore.cancelled.set()
                self._restore = None

    def _begin_restore(
        self, install_dir: str, *, recover: bool = False, full: bool = False,
        start_requested: bool = False,
    ) -> None:
        """只在工作线程读清单、遍历安装目录和进行损坏自检。"""
        check = _RuntimeRestore(install_dir, recover, full, start_requested)
        with self._lock:
            self._cancel_restore()
            self._restore = check
            self._snap.install_dir = install_dir
            self._set_state(ServiceState.SERVICE_STARTING if start_requested else ServiceState.RUNTIME_CHECKING)

        def inspect() -> _RestoredRuntime:
            root, validation = self._inspect_installation(check)
            if check.cancelled.is_set():
                raise InterruptedError
            # 模型指纹变动时依赖检查可能读取整份权重，也不能占用 GUI 线程。
            return _RestoredRuntime(
                root, relativize_install_dir(root), validation, self._build_dependencies(root)
            )

        def finished(result) -> None:
            if not check.cancelled.is_set():
                self._restoreFinished.emit(check, result)

        self._submit(inspect, finished, finished)

    def _inspect_installation(self, check: _RuntimeRestore) -> tuple[str, RuntimeValidation]:
        def validate(path: str) -> RuntimeValidation:
            return validate_runtime(path, full=check.full, cancelled=check.cancelled)

        recorded = check.install_dir
        validation = validate(recorded)
        # 仅打包版认领程序旁的便携安装，优先新目录，兼容旧版 pymss。
        # 原路径的检查结果直接复用，避免正常安装每次启动都扫描两遍。
        if (
            check.recover and getattr(sys, "frozen", False)
            and validation.status in (RuntimeStatus.MISSING, RuntimeStatus.DAMAGED)
        ):
            base = portable_base_dir()
            for name in (RUNTIME_DIR_NAME, LEGACY_RUNTIME_DIR_NAME):
                candidate = base / name
                if check.cancelled.is_set():
                    raise InterruptedError
                try:
                    if not candidate.is_dir() or candidate.resolve() == Path(recorded).resolve():
                        continue
                    healed = validate(str(candidate))
                except InterruptedError:
                    raise
                except (OSError, ValueError):
                    continue
                if healed.status is RuntimeStatus.READY:
                    return str(candidate), healed
        if validation.status is RuntimeStatus.DAMAGED and not check.cancelled.is_set():
            validation = self._arbitrate_damaged_runtime(recorded, validation, cancelled=check.cancelled)
        return recorded, validation

    @pyqtSlot(object, object)
    def _finish_restore(self, check: _RuntimeRestore, result: _RestoredRuntime | Exception) -> None:
        # 保存设置会读取工作台控件，必须回到 Qt 线程。已切换环境的结果作废。
        with self._lock:
            if self._shutdown_requested or self._restore is not check:
                return
            self._restore = None
            if self._snap.state not in (ServiceState.RUNTIME_CHECKING, ServiceState.SERVICE_STARTING):
                return
            if isinstance(result, Exception):
                self._fail(result)
                return
            self._snap.install_dir = result.install_dir
            self._apply_runtime_validation(result.validation)
            self._snap.dependencies = result.dependencies
            start = check.start_requested and result.validation.status is RuntimeStatus.READY
            if start:
                # AI 打轴在另一线程轮询，不能在保存设置时短暂回到「服务未启动」。
                self._snap.state = ServiceState.SERVICE_STARTING
        if check.recover:
            if result.saved_path != str(self._settings.get("install_dir", "")).strip():
                self._settings["install_dir"] = result.saved_path
                self._persist()
            if result.install_dir != check.install_dir:
                self._log(f"检测到已保存的安装位置失效，已改用 {result.install_dir}。")
        if start:
            self._start_service(result.validation)
        else:
            self._emit()

    def _apply_runtime_validation(self, result) -> None:
        mapping = {
            RuntimeStatus.READY: ServiceState.INSTALLED_STOPPED,
            RuntimeStatus.MISSING: ServiceState.INSTALL_MISSING,
            RuntimeStatus.DAMAGED: ServiceState.INSTALL_DAMAGED,
            RuntimeStatus.INCOMPATIBLE: ServiceState.VERSION_INCOMPATIBLE,
        }
        self._snap.state = mapping[result.status]
        self._snap.error = "" if result.status is RuntimeStatus.READY else result.message
        self._snap.pymss_version = result.package.pymss_version if result.package else ""

    def _registry_path(self, install_dir: str = "") -> Path | None:
        """工作台自己的用户模型清单路径；返回 None 表示当前模式不支持注册模型。

        托管安装放在安装目录下；**外部可执行环境的服务同样由工作台启动**，用的是
        ``service.py`` 传给它的 ``PYMSS_USER_MODELS``，因此必须用同一个文件，否则
        写进去的模型服务读不到。只有「直接连一个已在运行的服务地址」这一种模式不
        支持——那个进程不归工作台管，也无从得知它读哪份清单。
        """
        install_dir = install_dir or str(self._snap.install_dir or "").strip()
        if install_dir:
            return Path(install_dir) / "manifests" / "external-models.json"
        if str(self._settings.get("external_executable", "")).strip():
            return self._existing_user_models_path()
        return None

    def _registry_unavailable_reason(self) -> str:
        """当前模式为什么不能注册模型（中文，直接给用户看）。"""
        if self._external_url or str(self._settings.get("external_server_url", "")).strip():
            return (
                "当前连接的是一个已在运行的外部 PyMSS 服务，工作台无法为它注册模型。"
                "请改用「选择已有的 PyMSS 环境」由工作台启动服务，或改用自动安装。"
            )
        return "请先完成 PyMSS 配置，再导入或映射模型。"

    def _registry(self, install_dir: str = "") -> ExternalModelRegistry | None:
        path = self._registry_path(install_dir)
        return ExternalModelRegistry(path) if path is not None else None

    def _external_bindings(self) -> dict[TaskType, str]:
        if self._registry_path() is None:
            return {}
        raw = self._settings.get("external_bindings")
        if not isinstance(raw, dict):
            return {}
        bindings: dict[TaskType, str] = {}
        for key, value in raw.items():
            try:
                bindings[TaskType(str(key))] = str(value)
            except ValueError:
                pass
        return bindings

    def _downloaded_model_names(self, install_dir: str = "") -> set[str]:
        names = {
            str(value)
            for value in (self._settings.get("downloaded_model_names") or [])
            if str(value).strip()
        }
        # Migrate the UI-only P0-C cache written before model-level tracking.
        for value in self._settings.get("downloaded_models") or []:
            try:
                preset = TASK_PRESETS[TaskType(str(value))]
            except (KeyError, ValueError):
                continue
            names.update(step.model for step in preset.steps)
        names.update(self._locally_present_models(install_dir))
        return names

    def _locally_present_models(self, install_dir: str) -> set[str]:
        """用户手动放进 models/ 的模型也算已下载（自动导入）。

        离线判断，服务没启动时也有效——否则明明有权重，任务卡仍会显示「需下载」。
        外部服务/外部环境不由工作台管理目录，不做此扫描。
        """
        if self._external_url or str(self._settings.get("external_executable", "")).strip():
            return set()
        install_dir = install_dir or str(self._snap.install_dir or "").strip()
        if not install_dir:
            return set()
        bindings = self._external_bindings()
        wanted = {
            step.model for task in TaskType if task not in bindings
            for step in effective_steps(self._settings, task)
        }
        try:
            return scan_local_models(install_dir, wanted)
        except Exception:  # 扫描永远不能拖垮状态刷新
            return set()

    def _save_downloaded_model_names(self, names: set[str]) -> None:
        clean = {str(name) for name in names if str(name).strip()}
        self._settings["downloaded_model_names"] = sorted(clean)
        self._settings["downloaded_models"] = sorted(
            task.value
            for task, preset in TASK_PRESETS.items()
            if all(step.model in clean for step in preset.steps)
        )

    def _service_available(self) -> bool:
        if self._external_url:
            return self._client is not None
        return self._service is not None and self._service.running and self._client is not None

    def _rebuild_dependencies(self) -> None:
        self._snap.dependencies = self._build_dependencies()

    def _build_dependencies(self, install_dir: str = "") -> dict[TaskType, TaskDependency]:
        service_on = self._service_available()
        downloaded_models = self._downloaded_model_names(install_dir)
        bindings = self._external_bindings()
        registry = self._registry(install_dir)
        try:
            external_status = registry.validate() if registry else {}
        except (OSError, ValueError):
            external_status = {task: "missing" for task in bindings}
        dependencies: dict[TaskType, TaskDependency] = {}
        for task in TaskType:
            if task in bindings:
                status = external_status.get(task, "ready" if self._external_url else "missing")
                ready = service_on and status in {"pending", "ready"}
                reason = ""
                badge = "外部模型"
                if status == "missing":
                    reason, badge = "已映射的 MSST 模型文件缺失", "外部模型缺失"
                elif status == "changed":
                    reason, badge = "已映射的 MSST 模型发生变化，请重新扫描", "外部模型已变化"
                elif status == "unsupported":
                    reason = (
                        registry.validation_error(task)
                        if registry is not None
                        else "该外部模型未通过真实加载验证"
                    )
                    reason = reason or "该外部模型未通过真实加载验证"
                    badge = "外部模型不兼容"
                elif status == "pending":
                    badge = "外部模型 · 待首次加载"
                elif not service_on:
                    reason = "需要先启动 PyMSS 服务"
                stem_problem = self._external_stem_problem(task, registry)
                if stem_problem:
                    # 轨名定不下来就不能提交任务，否则服务会直接拒绝请求。
                    ready = False
                    reason, badge = stem_problem, "输出轨无法确定"
                # 和声伴奏任务改为单阶段（karaoke 模型直接处理原曲取 other），
                # 不再依赖人声模型做二级分离，因此没有额外的前置下载。
                download_bytes = 0
                dependencies[task] = TaskDependency(
                    task,
                    ready,
                    badge,
                    reason,
                    download_bytes=download_bytes,
                    is_external=True,
                )
            else:
                missing_steps: dict[str, SeparationStep] = {
                    step.model: step
                    for step in self._steps_for_task(task)
                    if step.model not in downloaded_models
                }
                missing_size = sum(step.size_bytes for step in missing_steps.values())
                if not missing_steps:
                    dependencies[task] = TaskDependency(
                        task,
                        service_on,
                        "就绪" if service_on else "已下载",
                        "" if service_on else "需要先启动 PyMSS 服务",
                    )
                    continue
                dependencies[task] = TaskDependency(
                    task,
                    False,
                    f"需下载 {format_size(missing_size)}",
                    "推荐模型尚未下载" if service_on else "需要先启动 PyMSS 服务",
                    download_bytes=missing_size,
                )
        return dependencies

    def _ready_state(self) -> ServiceState:
        """Combine service health with the most actionable external-model state."""
        registry = self._registry()
        bindings = self._external_bindings()
        if not registry or not bindings:
            return ServiceState.SERVICE_READY
        try:
            statuses = registry.validate()
        except (OSError, ValueError):
            return ServiceState.EXTERNAL_MODEL_MISSING
        values = {statuses.get(task, "missing") for task in bindings}
        if "missing" in values:
            return ServiceState.EXTERNAL_MODEL_MISSING
        if "changed" in values:
            return ServiceState.EXTERNAL_MODEL_CHANGED
        if "unsupported" in values:
            return ServiceState.EXTERNAL_MODEL_UNSUPPORTED
        if values and values <= {"ready"}:
            return ServiceState.EXTERNAL_MODEL_READY
        return ServiceState.SERVICE_READY

    def _resolve_media_input(self, source: Path, progress) -> Path:
        """Return the audio the models can read, demuxing a video once per batch.

        Audio inputs pass straight through, so projects that never touch video
        keep working without ffmpeg configured at all.
        """

        if not is_video_input(source):
            return source
        with self._demux_lock:
            cached = self._demuxed
            if (
                cached is not None
                and cached[0] == str(source)
                and cached[1].is_file()
            ):
                return cached[1]
            if self._demux_dir is None:
                self._demux_dir = tempfile.TemporaryDirectory(
                    prefix="karaoke-demux-"
                )
            progress(STAGE_PREPARE, source.name)
            self._log(f"正在从视频中提取音轨：{source.name}")
            extracted = extract_audio_track(
                source,
                Path(self._demux_dir.name),
                ffmpeg_dir=self._ffmpeg_dir or None,
                cancelled=self._task_cancel,
            )
            self._demuxed = (str(source), extracted)
            self._log(f"音轨提取完成：{extracted.name}")
            return extracted

    def _release_demux(self) -> None:
        # 批次收尾：顺带保存的输出轨与解复用音轨同生命周期。
        self._shared_stems.release()
        with self._demux_lock:
            holder, self._demux_dir = self._demux_dir, None
            self._demuxed = None
        if holder is not None:
            try:
                holder.cleanup()
            except OSError:
                # 清不掉只是留下一份临时文件，不该把结束流程带崩。
                pass

    def _set_ready_state(self) -> None:
        # 走到这里说明整批已经收尾（成功、失败或取消），解复用的中间音轨可以扔了。
        self._release_demux()
        with self._lock:
            self._rebuild_dependencies()
        self._set_state(self._ready_state())

    # ---- wizard and installation -------------------------------------
    def start_wizard(self, flow: str) -> None:
        if flow not in {
            FLOW_FULL,
            FLOW_REUSE_MSST,
            FLOW_EXISTING,
            FLOW_REMAP_MSST,
            FLOW_UPGRADE,
        }:
            raise ValueError(SourceMessage("未知配置流程：{flow}", flow=flow))
        if flow not in {FLOW_EXISTING, FLOW_REMAP_MSST, FLOW_UPGRADE}:
            self._cancel_restore()
            self._set_state(ServiceState.LOCATION_REQUIRED)

    def confirm_install_location(self, path: str) -> None:
        raw = str(path or "").strip()
        if not raw:
            raise ValueError("请选择 PyMSS 安装目录。")
        target = Path(raw).expanduser()
        self._cancel_restore()
        with self._lock:
            self._snap.install_dir = str(target.resolve())
        self._emit()

    def prepare_install_choice(self) -> tuple[str, int]:
        """Freeze this confirmation's hardware variant before any large transfer."""
        variant = managed_runtime_variant(
            prefer_cuda=(
                bool(self._settings["prefer_cuda"])
                if "prefer_cuda" in self._settings
                else None
            )
        )
        self._settings["runtime_variant"] = variant
        # The base is currently about 153 MB. Keep conservative headroom while
        # the exact package size remains authoritative after fetching its small
        # manifest; the large torch wheel size is pinned exactly.
        estimated_base = 160 * 1024**2
        total = estimated_base + int(TORCH_WHEELS[variant]["size"])
        label = "CPU" if variant == PYMSS_CPU_VARIANT else "NVIDIA CUDA 12.8"
        return label, total

    def start_install(self) -> None:
        self._cancel_restore()
        if not self._snap.install_dir:
            self._fail("尚未选择 PyMSS 安装目录。")
            return
        self._install_cancel = threading.Event()
        variant = str(self._settings.get("runtime_variant", "")).strip()
        if variant not in TORCH_WHEELS:
            try:
                variant = managed_runtime_variant(
                    prefer_cuda=(
                        bool(self._settings["prefer_cuda"])
                        if "prefer_cuda" in self._settings
                        else None
                    )
                )
            except Exception as exc:
                self._fail(exc)
                return
        self._settings["runtime_variant"] = variant
        self._snap.download_done = 0
        self._snap.download_total = 0
        self._set_state(ServiceState.RUNTIME_DOWNLOADING)
        install_dir = self._snap.install_dir

        def operation():
            preflight_install_destination(install_dir)
            if not self._stop_owned_service(5.0):
                raise RuntimeError("无法停止正在运行的 PyMSS 服务，请稍后重试。")
            manifest_url = runtime_manifest_url(variant)
            self._log(f"PyMSS Runtime 清单：{manifest_url}")
            package = fetch_runtime_package(manifest_url)
            for index, part in enumerate(package.archive_parts, start=1):
                self._log(f"PyMSS 底座分片 {index}：{part.url}")
            if package.torch_wheel is not None:
                self._log(f"PyTorch wheel：{package.torch_wheel.url}")
            with self._lock:
                self._snap.download_total = package.download_size
            self._emit()

            def progress(done: int, total: int) -> None:
                with self._lock:
                    self._snap.download_done = done
                    self._snap.download_total = total
                self._emit()

            installer = self._runtime_installer_factory()
            result = installer.install(
                package,
                install_dir,
                progress=progress,
                cancelled=self._install_cancel,
                post_install_check=self._post_install_smoke,
            )
            return result

        def success(result) -> None:
            with self._lock:
                self._snap.download_done = self._snap.download_total
            self._set_state(ServiceState.RUNTIME_VERIFYING)
            self._settings["install_dir"] = relativize_install_dir(install_dir)
            self._settings["expected_pymss_version"] = PYMSS_VERSION
            self._settings.pop("external_server_url", None)
            self._settings.pop("external_executable", None)
            self._persist()
            with self._lock:
                self._apply_runtime_validation(result)
                self._rebuild_dependencies()
            self._emit()
            self._log(f"PyMSS {PYMSS_VERSION} 托管 Runtime 安装完成。")

        def failure(exc: Exception) -> None:
            if self._install_cancel.is_set():
                persisted = resolve_install_dir(
                    str(self._settings.get("install_dir", ""))
                )
                if persisted:
                    self._begin_restore(persisted, full=True)
                else:
                    self._set_state(ServiceState.LOCATION_REQUIRED)
                self._log("PyMSS Runtime 安装已取消，原有安装保持不变。")
            else:
                self._fail(exc)

        self._log(f"开始下载 PyMSS 托管 Runtime（{variant}）。")
        self._submit(operation, success, failure)

    def _post_install_smoke(self, install_dir: Path) -> None:
        self._set_state(ServiceState.RUNTIME_VERIFYING)
        self._smoke_managed_runtime(str(install_dir))

    def _smoke_managed_runtime(
        self, install_dir: str, *, cancelled=None
    ) -> None:
        """Start the freshly installed server once and verify its API contract."""
        service = self._service_factory.start(
            install_dir,
            source=self._download_source(),
            device=str(self._settings.get("device", "auto")),
            cancelled=cancelled if cancelled is not None else self._install_cancel,
        )
        try:
            checks = service.client.capability_checks()
            failed = [name for name, ok, _detail in checks if not ok]
            if not checks or failed:
                detail = SourceMessage.join_parts("{left}、{right}", (SourceMessage(name) for name in failed)) if failed else SourceMessage("未返回能力检测结果")
                raise RuntimeError(SourceMessage("PyMSS 安装后服务能力检查失败：{detail}。", detail=detail))
        finally:
            if not service.stop(timeout_seconds=5.0):
                raise RuntimeError("PyMSS 安装冒烟服务未能正常停止。")

    def _arbitrate_damaged_runtime(
        self, install_dir: str, validation: RuntimeValidation, *, cancelled: threading.Event | None = None,
    ) -> RuntimeValidation:
        """清单口径报损坏时的功能仲裁（只能在执行线程调用）。

        DAMAGED 的常见成因不是文件真坏了，而是受信方（AI 打轴方案 B
        的增量 pip、用户手动维护）改动了清单登记在案的共用包后清单
        没跟上。起一次真实桥接进程跑能力探测即可分辨：通过说明运行
        时功能完好，按磁盘现状重登记清单并返回新结论；失败才维持
        「文件缺失或损坏」。清单本就不是安全边界（能写文件就能写
        清单），以「能不能跑」为准与用户的实际受损面一致。
        """
        if cancelled is None:
            cancelled = self._probe_cancel
        try:
            self._smoke_managed_runtime(install_dir, cancelled=cancelled)
        except Exception as exc:
            self._log(f"运行环境功能自检未通过：{exc}")
            return validation
        if cancelled.is_set():
            return validation
        self._log("运行环境功能自检通过，按当前安装内容重新登记清单。")
        try:
            return resync_installed_manifest(install_dir)
        except Exception as exc:
            self._log(f"运行环境清单再登记失败：{exc}")
            return validation

    def cancel_install(self) -> None:
        self._install_cancel.set()
        self._log("正在取消 PyMSS Runtime 下载……")

    def note_runtime_changed(self) -> bool:
        """宿主通知：托管解释器被受信方增量修改（如 AI 打轴安装依赖）。

        嵌入的 AI 打轴走方案 B 向托管解释器 pip 安装依赖，会改动清单
        登记在案的共用包（升级/降级），不重登记清单的话下次启动即报
        「文件缺失或损坏」。按磁盘现状重建后重新校验；通过时若桥接
        进程还在跑则顺手重启（见 ``_restart_service_after_runtime_change``）。
        """
        install_dir = resolve_install_dir(
            str(self._settings.get("install_dir", ""))
        )
        if not install_dir:
            return False
        try:
            result = resync_installed_manifest(install_dir)
        except Exception as exc:
            self._log(f"运行环境清单再登记失败：{exc}")
            return False
        self._cancel_restore()
        with self._lock:
            self._snap.install_dir = install_dir
            self._apply_runtime_validation(result)
            self._rebuild_dependencies()
        self._emit()
        if result.status is RuntimeStatus.READY:
            self._log("运行环境清单已按当前安装内容重新登记。")
            self._restart_service_after_runtime_change()
            return True
        self._log(f"清单再登记后校验未通过：{result.message}")
        return False

    def _restart_service_after_runtime_change(self) -> None:
        """共享解释器被增量修改后，重启工作台自己拉起的桥接进程。

        桥接进程常驻且延迟到首个任务才 import pymss/torch：pip 原地
        升级/降级共用包后，旧进程的内存态与磁盘不一致，继续接任务可能
        在 native 层挂死——行协议没有超时，挂死对上层就是「分离永远
        进行中」。外部 HTTP 服务（``external_server_url``）的进程不是
        工作台拉起的，不能替用户重启；有分离任务在执行时不打断任务，
        引导任务结束后手动重启。
        """
        if self._external_url:
            return
        service = self._service
        if service is None or not service.running:
            return
        if self._snap.pending_task is not None:
            self._log(
                "共享运行环境已被增量修改，但当前有分离任务在执行；"
                "为避免打断任务暂不重启服务，任务结束后请手动重启分离服务。"
            )
            return
        self._log("共享运行环境已被增量修改，正在重启分离服务以加载新依赖。")
        self._set_state(ServiceState.SERVICE_STARTING)

        def restart(stopped: bool) -> None:
            if self._shutdown_requested:
                return
            if not stopped:
                self._fail("无法停止正在运行的 PyMSS 服务，请手动重启后重试。")
                return
            self.start_service()

        self._submit(lambda: self._stop_owned_service(5.0), restart)

    def cleanup_incomplete(self) -> None:
        self._install_cancel.set()
        self._scan_cancel.set()
        persisted = resolve_install_dir(
            str(self._settings.get("install_dir", ""))
        )
        if persisted:
            self._begin_restore(persisted)
            return
        self._cancel_restore()
        self._snap = SeparationSnapshot()
        with self._lock:
            self._rebuild_dependencies()
        self._emit()

    def repair_install(self) -> None:
        self.start_install()

    def reinstall(self) -> None:
        self.start_install()

    def relocate_install(self, path: str) -> None:
        self.confirm_install_location(path)
        self._settings["install_dir"] = relativize_install_dir(
            self._snap.install_dir
        )
        self._persist()
        self._begin_restore(self._snap.install_dir)

    def remove_configuration(self) -> None:
        self._cancel_restore()
        self._install_cancel.set()
        self._task_cancel.set()
        self._stop_owned_service(3.0)
        for key in (
            "install_dir",
            "external_executable",
            "external_server_url",
            "expected_pymss_version",
            "probed_pymss_version",
            "downloaded_models",
            "downloaded_model_names",
            "external_bindings",
        ):
            self._settings.pop(key, None)
        with self._lock:
            self._snap = SeparationSnapshot()
            self._client = None
            self._external_url = False
            self._rebuild_dependencies()
        self._persist()
        self._emit()

    # ---- old MSST discovery ------------------------------------------
    def start_msst_scan(self, root: str) -> None:
        self._scan_cancel.set()
        self._scan_cancel = threading.Event()
        self.msstScanStarted.emit()
        cancelled = self._scan_cancel

        def success(candidates: list[ExternalModelCandidate]) -> None:
            if cancelled.is_set():
                return
            self._scan_candidates = {item.candidate_id: item for item in candidates}
            self._settings["legacy_msst_root"] = str(Path(root).resolve())
            self._persist()
            self.msstScanFinished.emit(candidates)
            self._log(f"MSST 模型扫描完成，发现 {len(candidates)} 个任务候选。")

        def failure(exc: Exception) -> None:
            if not cancelled.is_set():
                self.msstScanFailed.emit(exception_message(exc))

        self._submit(lambda: scan_msst_models(root, cancelled=cancelled), success, failure)

    def cancel_msst_scan(self) -> None:
        self._scan_cancel.set()

    def bind_external_model(self, task: TaskType, candidate_id: str) -> None:
        candidate = self._scan_candidates.get(candidate_id)
        if candidate is None or candidate.task is not task or not candidate.bindable:
            raise ValueError("所选 MSST 模型不是当前任务的有效候选。")
        registry = self._registry()
        if registry is None:
            raise RuntimeError(self._registry_unavailable_reason())
        name = registry.bind(task, candidate)
        raw = self._settings.setdefault("external_bindings", {})
        raw[task.value] = name
        self._persist()
        with self._lock:
            self._rebuild_dependencies()
        self._emit()
        self._log(f"已将 {candidate.display_name} 映射到{TASK_SPECS[task].title}。")

    def start_folder_scan(self, folder: str) -> None:
        target = str(folder or "").strip()
        if not target:
            return
        install_dir = str(self._snap.install_dir or "")
        preferred = {
            task: TASK_PRESETS[task].steps[-1].model for task in TaskType
        }
        self.folderScanStarted.emit()

        client = self._client

        def operation():
            # 架构信息优先问正在运行的服务：外部 PyMSS 环境没有托管安装目录，
            # 读不到内置的 model_catalog.json，只靠本地文件会一个都匹配不上。
            catalog_types: dict[str, str] = {}
            if client is not None:
                try:
                    for row in client.catalog_models(supported=True):
                        info = row.get("pymss") if isinstance(row, dict) else None
                        if not isinstance(info, dict):
                            continue
                        model_type = str(info.get("model_type") or "")
                        if not model_type:
                            continue
                        for key in [info.get("name"), *(info.get("aliases") or [])]:
                            name = str(key or "").strip()
                            if name:
                                catalog_types[name] = model_type
                                catalog_types.setdefault(Path(name).stem, model_type)
                except Exception:
                    catalog_types = {}  # 拿不到就退回本地 catalog
            candidates = scan_folder(
                target, install_dir=install_dir, catalog_types=catalog_types
            )
            return candidates, match_tasks(candidates, preferred)

        def success(result) -> None:
            candidates, matched = result
            # 候选进缓存，界面确认后按 candidate_id 走既有的绑定路径。
            self._scan_candidates.update(
                {item.candidate_id: item for item in candidates}
            )
            self.folderScanFinished.emit(
                candidates, {task: item.candidate_id for task, item in matched.items()}
            )

        self._submit(
            operation,
            success,
            lambda exc: self.folderScanFailed.emit(exception_message(exc) or type(exc).__name__),
        )

    def import_local_model(
        self,
        task: TaskType,
        *,
        weight_path: str,
        config_path: str,
        model_type: str,
        display_name: str = "",
    ) -> None:
        registry = self._registry()
        if registry is None:
            self.localImportFailed.emit(self._registry_unavailable_reason())
            return

        def operation() -> ExternalModelCandidate:
            # 哈希大文件可能要几秒，放到工作线程，别卡住 GUI。
            return build_local_candidate(
                weight_path=weight_path,
                config_path=config_path or None,
                model_type=model_type,
                task=task,
                display_name=display_name,
            )

        def success(candidate: ExternalModelCandidate) -> None:
            if not candidate.bindable:
                self.localImportFailed.emit(
                    SourceMessage("{status}：{detail}", status=SourceMessage(candidate.status), detail=candidate.detail)
                )
                return
            name = registry.bind(task, candidate)
            raw = self._settings.setdefault("external_bindings", {})
            raw[task.value] = name
            # 本地导入的模型直接顶掉该任务的 catalog 覆盖，避免两套配置打架。
            self._scan_candidates[candidate.candidate_id] = candidate
            self._persist()
            with self._lock:
                self._rebuild_dependencies()
            self._emit()
            self._log(
                f"已导入本地模型 {candidate.display_name} 并绑定到"
                f"{TASK_SPECS[task].title}；原文件未被复制或修改。"
            )
            self.localImportFinished.emit(candidate)
            # PyMSS 在进程内缓存用户模型清单，不重载就会报
            # "Unknown pymss model: krok_local_..."。
            self.finish_external_mapping()

        self._submit(
            operation,
            success,
            lambda exc: self.localImportFailed.emit(exception_message(exc) or type(exc).__name__),
        )

    def unbind_external_model(self, task: TaskType) -> None:
        registry = self._registry()
        if registry is not None:
            registry.unbind(task)
        raw = self._settings.get("external_bindings")
        removed = False
        if isinstance(raw, dict):
            removed = raw.pop(task.value, None) is not None
        if removed:
            self._persist()
            self._log(f"已移除{TASK_SPECS[task].title}的外部模型引用；原文件未被修改。")
        with self._lock:
            self._rebuild_dependencies()
        self._emit()

    # ── 设置：按任务自选模型与输出轨 ──────────────────────────────
    def request_catalog_models(self) -> None:
        client = self._client
        if client is None:
            self.catalogModelsFailed.emit("请先启动 PyMSS 服务，再选择模型。")
            return
        def operation() -> list[CatalogModel]:
            rows = client.catalog_models(supported=True)
            models: list[CatalogModel] = []
            for row in rows:
                info = row.get("pymss") if isinstance(row, dict) else None
                if not isinstance(info, dict):
                    continue
                name = str(info.get("name") or "").strip()
                if not name:
                    continue
                local = info.get("local") if isinstance(info.get("local"), dict) else {}
                models.append(
                    CatalogModel(
                        name=name,
                        category=str(info.get("category") or ""),
                        architecture=str(info.get("architecture") or ""),
                        size_bytes=int(info.get("size_bytes") or 0),
                        downloaded=bool(local.get("complete")),
                    )
                )
            models.sort(key=lambda item: (item.category, item.name))
            return models

        self._submit(
            operation,
            lambda models: self.catalogModelsFinished.emit(models),
            lambda exc: self.catalogModelsFailed.emit(
                SourceMessage("读取模型列表失败：{exc}", exc=exception_message(exc))
            ),
            detached=bool(self._external_url),
        )

    def request_model_stems(self, model: str) -> None:
        name = str(model or "").strip()
        if not name:
            return
        client = self._client
        if client is None:
            self.modelStemsFailed.emit(name, "请先启动 PyMSS 服务。")
            return
        source = self._download_source()
        model_dir = str(Path(self._snap.install_dir) / "models") if self._snap.install_dir else ""

        def operation() -> tuple[str, ...]:
            text = client.model_config_text(name, source=source, model_dir=model_dir or None)
            return parse_model_stems(text)

        def success(stems: tuple[str, ...]) -> None:
            if stems:
                self.modelStemsFinished.emit(name, stems)
            else:
                # 宁可让用户换一个模型，也不给出可能错误的轨名。
                self.modelStemsFailed.emit(
                    name, "无法从该模型的配置中读出输出轨，请换一个模型。"
                )

        self._submit(
            operation,
            success,
            lambda exc: self.modelStemsFailed.emit(name, SourceMessage(
                "读取模型配置失败：{exc}",
                exc=exception_message(exc),
            )),
            detached=bool(self._external_url),
        )

    def set_task_model(self, task: TaskType, model: str, stem: str, size_bytes: int) -> None:
        raw = self._settings.get(TASK_MODEL_OVERRIDES_KEY)
        overrides = dict(raw) if isinstance(raw, dict) else {}
        name, track = str(model or "").strip(), str(stem or "").strip()
        if not name or not track:
            if overrides.pop(task.value, None) is None:
                return
            self._log(f"{TASK_SPECS[task].title}已恢复为推荐模型。")
        else:
            overrides[task.value] = {
                "model": name,
                "stem": track,
                "size_bytes": max(0, int(size_bytes or 0)),
            }
            self._log(f"{TASK_SPECS[task].title}改用模型 {name}（输出轨 {track}）。")
        self._settings[TASK_MODEL_OVERRIDES_KEY] = overrides
        self._persist()
        self._refresh_remote_model_status()

    def finish_external_mapping(self) -> None:
        """Make PyMSS reload its process-local user-model registry cache."""
        self._persist()
        if self._service is None or not self._service.running:
            with self._lock:
                self._rebuild_dependencies()
            self._emit()
            return
        self._set_state(ServiceState.SERVICE_STOPPING)

        def restart(_stopped: bool) -> None:
            if not self._shutdown_requested:
                self.start_service()

        self._submit(lambda: self._stop_owned_service(5.0), restart)
        self._log("外部模型映射已更新，正在重启托管服务以加载新清单。")

    def suggested_msst_root(self) -> str:
        return str(self._settings.get("legacy_msst_root", ""))

    def bound_external_candidate(self, task: TaskType) -> str:
        registry = self._registry()
        return registry.candidate_id(task) if registry is not None else ""

    # ---- existing environment ---------------------------------------
    def _external_work_root(self) -> Path:
        configured = str(self._settings.get("external_work_dir", "")).strip()
        if configured:
            return Path(configured)
        if sys.platform == "darwin":
            from krok_helper.settings import get_settings_path

            return get_settings_path().parent / "PyMSSExternal"
        if sys.platform.startswith("linux"):
            data_home = Path(
                os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
            )
            # 与 config 目录同一套小写连字符合名（lin-k-lyrics，自动带 Dev 档位）。
            return (
                data_home
                / effective_app_name().lower().replace(" ", "-")
                / "PyMSSExternal"
            )
        appdata = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        root = Path(appdata) if appdata else Path.cwd()
        current = root / APP_NAME / "PyMSSExternal"
        if current.exists():
            return current
        # 这个目录在 %LOCALAPPDATA% 下，不在 migrate_app_data_dir 的搬迁范围内，
        # 所以改名后要自己回退到历史应用名，免得把已装好的外部 PyMSS 环境丢掉。
        for legacy_name in LEGACY_APP_NAMES:
            legacy = root / legacy_name / "PyMSSExternal"
            if legacy.exists():
                return legacy
        return current

    def _download_source(self) -> str:
        source = str(self._settings.get("download_source", "modelscope")).strip()
        if source == "github":
            source = "huggingface"
            self._settings["download_source"] = source
        if source not in {"modelscope", "huggingface", "hf-mirror"}:
            source = "modelscope"
        return source

    def _download_sources(self) -> tuple[str, ...]:
        selected = self._download_source()
        return tuple(
            dict.fromkeys((selected, "modelscope", "huggingface", "hf-mirror"))
        )

    def _local_model_dir(self) -> Path | None:
        """Return the model directory only when it is visible on this computer."""
        if self._external_url:
            return None
        if str(self._settings.get("external_executable", "")).strip():
            return self._existing_model_dir()
        install_dir = str(self._snap.install_dir or "").strip()
        return Path(install_dir) / "models" if install_dir else None

    @staticmethod
    def _catalog_file_names(files: object) -> set[str]:
        names: set[str] = set()
        if not isinstance(files, list):
            return names
        for item in files:
            if not isinstance(item, dict):
                continue
            for key in ("filename", "path", "local_path", "remote_url"):
                value = str(item.get(key, "")).strip()
                if not value:
                    continue
                path = unquote(urlsplit(value).path) if "://" in value else value
                name = Path(path.replace("\\", "/")).name
                if name:
                    names.add(name.removesuffix(".part"))
        return names

    @staticmethod
    def _downloaded_file_bytes(model_dir: Path, file_names: set[str]) -> int:
        """Measure the currently retained bytes for one catalog model."""
        if not model_dir.is_dir():
            return 0
        total = 0
        try:
            paths = model_dir.rglob("*")
            for path in paths:
                try:
                    if not path.is_file():
                        continue
                    base_name = path.name.removesuffix(".part")
                    if file_names and base_name not in file_names:
                        continue
                    if not file_names and not path.name.endswith(".part"):
                        continue
                    total += path.stat().st_size
                except OSError:
                    continue
        except OSError:
            return 0
        return total

    def _set_model_download_progress(self, done: int, total: int) -> None:
        with self._lock:
            if self._snap.state is not ServiceState.MODEL_DOWNLOADING:
                return
            bounded = min(max(0, int(done)), max(0, int(total)))
            if bounded == self._snap.download_done:
                return
            self._snap.download_done = bounded
            self._progress.download_done = bounded
            progress = copy.deepcopy(self._progress)
        self._emit()
        if not self._shutdown_requested:
            self.taskProgressChanged.emit(progress)

    def _monitor_model_download(
        self,
        *,
        model_dir: Path,
        file_names: set[str],
        completed_before: int,
        expected_bytes: int,
        total_bytes: int,
        stopped: threading.Event,
    ) -> None:
        while not stopped.wait(0.2):
            retained = self._downloaded_file_bytes(model_dir, file_names)
            current = completed_before + min(retained, expected_bytes)
            self._set_model_download_progress(current, total_bytes)

    def _separation_progress_path(self) -> Path | None:
        if self._external_url:
            return None
        service_root = getattr(self._service, "install_dir", None)
        if service_root:
            return Path(service_root) / "logs" / "separation-progress.json"
        install_dir = str(self._snap.install_dir or "").strip()
        return (
            Path(install_dir) / "logs" / "separation-progress.json"
            if install_dir
            else None
        )

    def _set_separation_device(self, device: str) -> None:
        with self._lock:
            self._snap.device = device
        self._emit()

    def _set_separation_progress(self, done: int, total: int) -> None:
        with self._lock:
            bounded_total = max(1, int(total))
            bounded_done = min(max(0, int(done)), bounded_total)
            if (
                bounded_done == self._progress.processing_done
                and bounded_total == self._progress.processing_total
                and self._progress.show_processing
            ):
                return
            self._progress.processing_done = bounded_done
            self._progress.processing_total = bounded_total
            self._progress.show_processing = True
            progress = copy.deepcopy(self._progress)
        if not self._shutdown_requested:
            self.taskProgressChanged.emit(progress)

    def _monitor_separation_progress(
        self, progress_path: Path, stopped: threading.Event
    ) -> None:
        last_updated = 0.0
        while not stopped.wait(0.2):
            try:
                payload = json.loads(progress_path.read_text(encoding="utf-8"))
                updated = float(payload.get("updated_at", 0))
                if updated <= last_updated or payload.get("status") != "running":
                    continue
                last_updated = updated
                self._set_separation_progress(
                    int(payload.get("done", 0)), int(payload.get("total", 1))
                )
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue

    def _existing_model_dir(self) -> Path:
        configured = str(self._settings.get("external_model_dir", "")).strip()
        environment = os.environ.get("PYMSS_MODEL_DIR", "").strip()
        return Path(configured or environment or (Path.home() / ".cache" / "pymss" / "models"))

    def _existing_user_models_path(self) -> Path:
        configured = str(self._settings.get("external_user_models", "")).strip()
        environment = os.environ.get("PYMSS_USER_MODELS", "").strip()
        return Path(
            configured
            or environment
            or (self._external_work_root() / "external-models.json" if sys.platform == "darwin"
                else Path.home() / ".cache" / "pymss" / "user_models.json")
        )

    def _intermediate_cache(self) -> IntermediateResultCache | None:
        """Return a cache only where model identity can be proven locally."""
        if self._external_url or str(self._settings.get("external_executable", "")).strip():
            return None
        if not str(self._snap.install_dir or "").strip():
            return None
        return IntermediateResultCache(Path(self._snap.install_dir) / "cache" / "intermediate")

    def _intermediate_cache_metadata(
        self,
        task: TaskType,
        step_index: int,
        step: SeparationStep,
        input_path: Path,
        output_format: str,
    ) -> dict | None:
        cache = self._intermediate_cache()
        if cache is None:
            return None
        model_identity: dict[str, object] = {"name": step.model}
        external_task = next(
            (
                bound_task
                for bound_task, model_name in self._external_bindings().items()
                if model_name == step.model
            ),
            None,
        )
        if external_task is not None:
            registry = self._registry()
            if registry is None:
                return None
            record = next(
                (
                    model
                    for model in registry.load()["models"]
                    if isinstance(model, dict) and model.get("name") == step.model
                ),
                None,
            )
            krok = record.get("krok", {}) if isinstance(record, dict) else {}
            if not str(krok.get("sha256", "")):
                return None
            model_identity.update(
                {
                    "weight_sha256": str(krok.get("sha256", "")),
                    "config_sha256": str(krok.get("config_sha256", "")),
                    "candidate_id": str(krok.get("candidate_id", "")),
                }
            )
        preset = TASK_PRESETS[task]
        return {
            "schema": 1,
            "input": input_fingerprint(input_path, cancelled=self._task_cancel),
            "pymss_version": PYMSS_VERSION,
            "preset_id": preset.preset_id,
            "preset_version": preset.version,
            "task": task.value,
            "step_index": step_index,
            "step": {
                "model": model_identity,
                "stems": list(step.stems),
                "input_from_previous": step.input_from_previous,
                "inference_params": list(step.inference_params),
            },
            "output_format": output_format,
        }

    def external_ai_python(self) -> str | None:
        selected = str(self._settings.get("external_executable", "")).strip()
        if sys.platform != "darwin" or not selected:
            return None
        try:
            return prepared_ai_python(resolve_external_python(selected), self._external_work_root())
        except (OSError, ValueError):
            return None

    @staticmethod
    def _version_command(executable: str) -> list[str]:
        path = Path(executable)
        python = path
        if not path.name.lower().startswith("python"):
            candidate = path.parent.parent / "python.exe"
            if candidate.is_file():
                python = candidate
        if python.name.lower().startswith("python"):
            return [
                str(python),
                "-c",
                "from importlib.metadata import version; print(version('pymss'))",
            ]
        return [str(path), "--help"]

    def _require_external_version(self, executable: str) -> str:
        if sys.platform == "darwin":
            executable = str(resolve_external_python(executable))
        completed = subprocess.run(
            self._version_command(executable),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            **hidden_subprocess_kwargs(),
        )
        output = (completed.stdout + " " + completed.stderr).strip()
        match = re.search(r"(?<!\d)(\d+\.\d+\.\d+)(?!\d)", output)
        version = match.group(1) if match else ""
        if completed.returncode != 0 or not version:
            raise _ExternalVersionMismatch("无法获取外部 PyMSS 环境版本，请重新检测环境。")
        return version

    def _probe_executable(self, executable: str, *, model_dir: str = "") -> tuple[list[tuple[str, bool, str]], str]:
        path = resolve_external_python(executable) if sys.platform == "darwin" else Path(executable)
        if not path.is_file():
            return [("PyMSS 可执行环境", False, "所选文件不存在")], ""
        completed = subprocess.run(
            self._version_command(str(path)),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            **hidden_subprocess_kwargs(),
        )
        output = (completed.stdout + " " + completed.stderr).strip()
        match = re.search(r"(?<!\d)(\d+\.\d+\.\d+)(?!\d)", output)
        version = match.group(1) if match else ""
        checks = [
            ("获取 PyMSS 版本", completed.returncode == 0 and bool(version), version or output),
        ]
        if not all(ok for _name, ok, _detail in checks):
            return checks, version
        service = self._service_factory.start(
            self._external_work_root(),
            executable=path,
            model_dir=Path(model_dir).expanduser() if model_dir else self._existing_model_dir(),
            user_models_path=self._existing_user_models_path(),
            source=self._download_source(),
            device=str(self._settings.get("device", "auto")),
        )
        try:
            capability = service.client.capability_checks()
        finally:
            service.stop()
        if not capability:
            capability = [("PyMSS 推理环境", False, "能力检测未返回结果")]
        if sys.platform == "darwin" and all(ok for _, ok, _ in capability):
            try:
                overlay = prepare_ai_python(path, self._external_work_root())
                capability.append(("AI 打轴增量环境", True, overlay))
            except Exception as exc:
                capability.append(("AI 打轴增量环境", False, exception_message(exc)))
        return [*checks, *capability], version

    def start_existing_check(
        self, *, executable: str = "", server_url: str = "", api_key: str = "", model_dir: str = ""
    ) -> None:
        self.existingCheckStarted.emit()
        key = (str(executable).strip(), str(server_url).strip(), str(api_key))
        if model_dir:
            key += (str(Path(model_dir).expanduser()),)
        self._existing_check_cache = None

        def operation():
            if server_url:
                client = PyMSSClient(server_url, api_key=api_key)
                return client.capability_checks(), "", client
            if model_dir and not Path(model_dir).expanduser().is_dir():
                raise ValueError("所选模型目录不存在。")
            checks, version = self._probe_executable(executable, model_dir=model_dir)
            return checks, version, None

        def success(result) -> None:
            checks, version, client = result
            if checks and all(ok for _name, ok, _detail in checks):
                self._existing_check_cache = (key, client, version)
            if version:
                self._settings["probed_pymss_version"] = version
            self.existingCheckFinished.emit(checks)

        self._submit(
            operation,
            success,
            lambda exc: self.existingCheckFailed.emit(exception_message(exc)),
        )

    def connect_existing(
        self, *, executable: str = "", server_url: str = "", api_key: str = "", model_dir: str = ""
    ) -> None:
        key = (str(executable).strip(), str(server_url).strip(), str(api_key))
        if model_dir:
            key += (str(Path(model_dir).expanduser()),)
        cached = self._existing_check_cache
        if cached is None or cached[0] != key:
            raise RuntimeError("连接信息尚未通过能力检测，请重新检测。")
        self._cancel_restore()
        if server_url:
            client = cached[1]
            if client is None:
                raise RuntimeError("外部 PyMSS 服务检测结果无效，请重新检测。")
            self._client = client
            self._external_url = True
            self._external_api_key = api_key
            self._settings["external_server_url"] = client.base_url
            self._settings.pop("external_executable", None)
            self._settings.pop("install_dir", None)
            self._snap.install_dir = ""
            self._snap.pymss_version = "API v1"
            info = client.health()
            self._snap.device = str(info.get("device") or "外部服务")
            self._set_ready_state()
        elif executable:
            self._settings["external_model_dir"] = str(Path(model_dir).expanduser()) if model_dir else ""
            if sys.platform.startswith("linux"):
                # Linux venv 的 bin/python 是指向系统解释器的符号链接，venv 靠
                # 「调用时的路径」定位 pyvenv.cfg；resolve 后 venv 失效，
                # import pymss 会直接失败。abspath 只规范化不解链接。
                self._settings["external_executable"] = os.path.abspath(executable)
            else:
                self._settings["external_executable"] = str(Path(executable).resolve())
            self._settings.pop("external_server_url", None)
            self._settings.pop("install_dir", None)
            self._snap.install_dir = ""
            self._snap.pymss_version = str(
                cached[2] or self._settings.get("probed_pymss_version", PYMSS_VERSION)
            )
            self._external_api_key = ""
            self._set_state(ServiceState.INSTALLED_STOPPED)
        else:
            raise ValueError("请选择 PyMSS 环境或填写服务地址。")
        self._settings["expected_pymss_version"] = PYMSS_VERSION
        self._existing_check_cache = None
        with self._lock:
            self._rebuild_dependencies()
        self._persist()
        self._emit()

    # ---- service lifecycle -------------------------------------------
    def start_service(self) -> None:
        with self._lock:
            if self._restore is not None:
                self._restore.start_requested = True
                self._set_state(ServiceState.SERVICE_STARTING)
                return
        self._start_service()

    def _start_service(self, checked: RuntimeValidation | None = None) -> None:
        if self._external_url and self._client is not None:
            self.refresh()
            return
        executable = str(self._settings.get("external_executable", "")).strip() or None
        root = self._snap.install_dir if not executable else str(self._external_work_root())
        if not root:
            self._fail("尚未配置可启动的 PyMSS 环境。")
            return
        self._service_cancel = threading.Event()
        self._set_state(ServiceState.SERVICE_STARTING)

        def operation():
            validation = None
            if not executable:
                # Normal startup checks the manifest, versions, presence and
                # sizes only. Full hashing of multi-GB Torch files is reserved
                # for explicit diagnostics and failure recovery.
                validation = checked if checked is not None else validate_runtime(root, full=False)
                if self._service_cancel.is_set():
                    raise InterruptedError("PyMSS 服务启动已取消。")
                if validation.status is RuntimeStatus.DAMAGED:
                    # 清单失配≠跑不起来（多为增量安装后清单没跟上）；
                    # 起服务前先功能仲裁，通过则重登记清单继续启动
                    validation = self._arbitrate_damaged_runtime(root, validation)
                if validation.status is not RuntimeStatus.READY:
                    return None, "", validation
            external_version = self._require_external_version(executable) if executable else ""
            resolved_executable = executable
            if executable and sys.platform == "darwin":
                resolved_executable = str(resolve_external_python(executable))
                prepare_ai_python(Path(resolved_executable), self._external_work_root())
            service = self._service_factory.start(
                root,
                executable=resolved_executable,
                model_dir=self._existing_model_dir() if executable else None,
                user_models_path=self._existing_user_models_path() if executable else None,
                source=self._download_source(),
                device=str(self._settings.get("device", "auto")),
                cancelled=self._service_cancel,
            )
            if executable and sys.platform == "darwin":
                checks = service.client.capability_checks()
                if not checks or not all(ok for _, ok, _ in checks):
                    service.stop()
                    raise RuntimeError('PyMSS 运行时已变化或能力检测失败，请重新关联环境。')
            if self._service_cancel.is_set():
                service.stop(timeout_seconds=2.0)
                raise InterruptedError("PyMSS 服务启动已取消。")
            return service, external_version, validation

        def success(result) -> None:
            service, external_version, validation = result
            if validation is not None and validation.status is not RuntimeStatus.READY:
                with self._lock:
                    self._apply_runtime_validation(validation)
                    self._rebuild_dependencies()
                self._emit()
                return
            if self._service_cancel.is_set():
                service.stop(timeout_seconds=2.0)
                self._set_state(ServiceState.INSTALLED_STOPPED)
                return
            self._service = service
            self._client = service.client
            self._external_url = False
            health = service.client.health()
            self._snap.device = str(health.get("device") or "自动选择")
            self._snap.pymss_version = external_version or self._snap.pymss_version or PYMSS_VERSION
            if external_version:
                self._settings["probed_pymss_version"] = external_version
                self._settings["expected_pymss_version"] = PYMSS_VERSION
                self._persist()
            self._refresh_remote_model_status()
            self._set_ready_state()
            self._log(f"PyMSS 服务已启动：http://127.0.0.1:{service.port}")

        def failure(exc: Exception) -> None:
            if self._service_cancel.is_set():
                self._set_state(ServiceState.INSTALLED_STOPPED)
                self._log("PyMSS 服务启动已取消。")
            elif isinstance(exc, _ExternalVersionMismatch):
                self._set_state(ServiceState.EXTERNAL_VERSION_INCOMPATIBLE, error=exception_message(exc))
            elif not executable:
                self._diagnose_managed_runtime_failure(exc)
            else:
                self._fail(exc)

        self._submit(operation, success, failure)

    def _stop_owned_service(self, timeout_seconds: float = 5.0) -> bool:
        service = self._service
        self._service = None
        self._client = None
        if service is None:
            return True
        return service.stop(timeout_seconds=timeout_seconds)

    def stop_service(self) -> None:
        if self._external_url:
            self._client = None
            self._external_url = False
            self._set_state(ServiceState.EXTERNAL_OFFLINE)
            return
        self._set_state(ServiceState.SERVICE_STOPPING)

        def success(_result) -> None:
            self._snap.device = ""
            self._snap.current_model = ""
            with self._lock:
                self._rebuild_dependencies()
            self._set_state(ServiceState.INSTALLED_STOPPED)

        self._submit(self._stop_owned_service, success)

    def cancel_start(self) -> None:
        with self._lock:
            if self._restore is not None:
                self._restore.start_requested = False
                self._set_state(ServiceState.RUNTIME_CHECKING)
                return
        self._service_cancel.set()
        self._submit(
            self._stop_owned_service,
            lambda _r: self._set_state(ServiceState.INSTALLED_STOPPED),
        )

    def refresh_on_first_show(self) -> None:
        # 托管安装建后端时已检查过，首次显示只需刷新外部服务或运行中的连接。
        if not self._snap.install_dir or self._service_available():
            self.refresh()

    def refresh(self, *, full: bool = False) -> None:
        check = self._restore
        if check is not None:
            if full and not check.full:
                self._begin_restore(
                    check.install_dir, recover=check.recover, full=True,
                    start_requested=check.start_requested,
                )
            return
        service_available = self._service_available()
        managed_service = (
            service_available
            and not self._external_url
            and not str(self._settings.get("external_executable", "")).strip()
        )
        if (
            (self._external_url and self._client is not None)
            or (service_available and not (full and managed_service))
            or self._settings.get("external_server_url")
        ):
            # Never perform network health checks on the Qt GUI thread.
            self._schedule_health_check()
            return
        if self._snap.install_dir:
            if self._runtime_check_future is not None and not self._runtime_check_future.done():
                return
            install_dir = self._snap.install_dir
            if full:
                self._set_state(ServiceState.RUNTIME_VERIFYING)

            def success(result) -> None:
                with self._lock:
                    self._apply_runtime_validation(result)
                    self._rebuild_dependencies()
                    if result.status is RuntimeStatus.READY and managed_service:
                        self._snap.state = self._ready_state()
                self._emit()

            def check() -> RuntimeValidation:
                result = validate_runtime(install_dir, full=full)
                if result.status is RuntimeStatus.DAMAGED:
                    result = self._arbitrate_damaged_runtime(install_dir, result)
                return result

            self._runtime_check_future = self._submit(check, success, self._fail)

    def _diagnose_managed_runtime_failure(self, error: Exception | str) -> None:
        """Hash the managed Runtime after a real execution failure."""
        install_dir = str(self._snap.install_dir or "").strip()
        if (
            not install_dir
            or self._external_url
            or str(self._settings.get("external_executable", "")).strip()
        ):
            self._fail(error)
            return
        active_check = self._runtime_check_future
        if active_check is not None and not active_check.done():
            original_error = exception_message(error) or type(error).__name__
            self._log("已有 Runtime 检查正在进行，完成后继续执行故障完整校验。")
            self._set_state(ServiceState.RUNTIME_VERIFYING)
            active_check.add_done_callback(
                lambda _future: self._diagnose_managed_runtime_failure(original_error)
            )
            return

        original_error = exception_message(error) or type(error).__name__
        self._log(f"运行失败，正在完整校验 PyMSS Runtime：{original_error}")
        self._set_state(ServiceState.RUNTIME_VERIFYING)

        def success(result) -> None:
            if result.status is RuntimeStatus.READY:
                self._log("PyMSS Runtime 完整校验通过，保留原始运行错误。")
                self._fail(original_error)
                return
            task = self._snap.pending_task
            with self._lock:
                self._apply_runtime_validation(result)
                self._rebuild_dependencies()
            self._log(f"PyMSS Runtime 完整校验失败：{result.message}")
            if task is not None:
                # 校验失败此前只清 pending 不发结果——等待结果信号的
                # 嵌入方（AI 打轴宿主）会永久挂起，补发失败结果
                # （pending 的清理由 _emit_task_failure_result 完成）
                self._emit_task_failure_result(
                    task,
                    SourceMessage(
                        "分离失败：PyMSS Runtime 校验未通过（{validation}）；原始错误：{reason}",
                        validation=result.message, reason=original_error,
                    ),
                )
            self._emit()

        def failure(diagnostic_error: Exception) -> None:
            self._log(f"PyMSS Runtime 诊断失败：{diagnostic_error}")
            self._fail(original_error)

        self._runtime_check_future = self._submit(
            lambda: validate_runtime(install_dir, full=True), success, failure
        )

    def _refresh_remote_model_status(self) -> None:
        if self._client is None:
            return
        downloaded_models: set[str] = set()
        model_names = {
            step.model
            for preset in TASK_PRESETS.values()
            for step in preset.steps
        }
        # 用户覆盖的模型同样要查本地状态，否则它的下载徽标永远不更新。
        for task in TaskType:
            model_names.update(step.model for step in self._steps_for_task(task))
        for model in model_names:
            try:
                detail = self._client.catalog_model(
                    model,
                    source=self._download_source(),
                )
                local = detail.get("pymss", {}).get("local", {})
                if bool(local.get("complete")):
                    downloaded_models.add(model)
            except Exception:
                pass
        self._save_downloaded_model_names(downloaded_models)
        with self._lock:
            self._rebuild_dependencies()
        self._persist()

    def _schedule_health_check(self) -> None:
        if self._shutdown_requested:
            return
        if self._health_future is not None and not self._health_future.done():
            return
        state = self._snap.state
        if state in {
            ServiceState.PROCESSING,
            ServiceState.MODEL_DOWNLOADING,
            ServiceState.MODEL_LOADING,
            ServiceState.RUNTIME_DOWNLOADING,
            ServiceState.RUNTIME_CHECKING,
            ServiceState.RUNTIME_VERIFYING,
            ServiceState.SERVICE_STARTING,
            ServiceState.SERVICE_STOPPING,
        }:
            return
        client = self._client
        reconnect_url = ""
        if client is None and state is ServiceState.EXTERNAL_OFFLINE:
            reconnect_url = str(self._settings.get("external_server_url", "")).strip()
            if reconnect_url:
                client = PyMSSClient(reconnect_url, api_key=self._external_api_key)
        if client is None:
            return
        if self._service is not None and not self._service.running:
            self._service = None
            self._client = None
            with self._lock:
                self._rebuild_dependencies()
            self._set_state(ServiceState.INSTALLED_STOPPED, error="PyMSS 服务进程已退出。")
            # 服务进程退出时挂起中的任务不会再有结果，补发失败结果
            # 防止等待方（AI 打轴宿主）永久挂起
            self._report_pending_task_failure("PyMSS 服务进程已退出，任务中断。")
            return

        def operation():
            return client, client.health(), bool(reconnect_url)

        def success(result) -> None:
            checked_client, health, reconnected = result
            if health.get("status") != "ok":
                raise RuntimeError("PyMSS 健康检查状态不是 ok。")
            if reconnected:
                self._client = checked_client
                self._external_url = True
                self._log("检测到外部 PyMSS 服务已恢复。")
            self._snap.device = str(health.get("device") or self._snap.device or "自动选择")
            # 服务是健康的，就不该继续停在错误态：任务级失败（例如 stem 不对）
            # 之前会把界面永久卡在「出现错误」，「重试」也走到这里但什么都不做。
            if self._snap.state in {ServiceState.EXTERNAL_OFFLINE, ServiceState.ERROR}:
                self._set_ready_state()

        def failure(exc: Exception) -> None:
            if self._external_url or reconnect_url:
                self._client = None
                self._external_url = False
                with self._lock:
                    self._rebuild_dependencies()
                self._set_state(ServiceState.EXTERNAL_OFFLINE, error=exception_message(exc))
                # 外部服务掉线时若仍有挂起任务，补发失败结果防等待方挂死
                self._report_pending_task_failure(f"外部 PyMSS 服务连接断开：{exc}")
            elif self._service is not None:
                self._fail(exc)

        self._health_future = self._submit(operation, success, failure)

    # ---- model download and separation -------------------------------
    def request_tasks(
        self,
        tasks,
        *,
        input_path: str,
        output_dir: str,
        output_format: str,
    ) -> None:
        ordered = [task for task in TaskType if task in set(tasks)]
        if not ordered:
            return
        self._queue_active = True
        self._task_queue = ordered[1:]
        with self._lock:
            self._snap.queue_total = len(ordered)
            self._snap.queue_done = 0
            self._snap.queued_tasks = tuple(self._task_queue)
        self.request_task(
            ordered[0],
            input_path=input_path,
            output_dir=output_dir,
            output_format=output_format,
        )

    def _finish_queue_item(self) -> bool:
        """一个任务结束（成功或失败）后推进队列；返回 True 表示已启动下一个。"""
        with self._lock:
            self._snap.queue_done += 1
            remaining = list(self._task_queue)
        if not remaining or self._task_cancel.is_set():
            self._task_queue = []
            self._queue_active = False
            with self._lock:
                self._snap.queued_tasks = ()
            return False
        nxt, self._task_queue = remaining[0], remaining[1:]
        with self._lock:
            self._snap.queued_tasks = tuple(self._task_queue)
        context = dict(self._task_context)
        # 队列内的下一个任务复用同一批输入与输出设置。
        self.request_task(
            nxt,
            input_path=context.get("input_path", ""),
            output_dir=context.get("output_dir", ""),
            output_format=context.get("output_format", "wav"),
        )
        return True

    def _report_task_failure(self, task: TaskType, reason: str) -> None:
        """把单个任务的失败作为一条结果上报，然后继续跑剩余任务。"""
        self._snap.pending_task = None
        self.resultReady.emit(
            TaskResult(
                task=task,
                title=TASK_SPECS[task].title,
                finished_at=time.strftime("%H:%M:%S"),
                files=[],
                error=reason,
            )
        )
        self._log(f"{TASK_SPECS[task].title}失败：{reason}")
        if not self._finish_queue_item():
            self._set_ready_state()

    def _emit_task_failure_result(self, task: TaskType, reason: str) -> None:
        """系统级终态（服务崩溃/Runtime 校验失败等）下为任务补发失败结果。

        这些终态此前只改快照状态：pending_task 保持置位、不发
        resultReady——分离页靠用户手动重试还能恢复，但等待结果信号的
        嵌入方（AI 打轴宿主）会永久挂起。统一在这里清 pending 并补发
        一条失败结果；队列不推进（系统级故障下剩余项也会同样失败，
        由用户重新发起整批）。pending 与任务不符（已被其他终态路径
        处理过）时跳过，保证同一任务只补发一条。
        """
        with self._lock:
            if self._snap.pending_task != task:
                return
            self._snap.pending_task = None
        self.resultReady.emit(
            TaskResult(
                task=task,
                title=TASK_SPECS[task].title,
                finished_at=time.strftime("%H:%M:%S"),
                files=[],
                error=reason,
            )
        )

    def _report_pending_task_failure(self, reason: str) -> None:
        """有任务挂起时的系统级失败：按当前 pending 任务补发结果。"""
        task = self._snap.pending_task
        if task is not None:
            self._log(f"{TASK_SPECS[task].title}失败：{reason}")
            self._emit_task_failure_result(task, reason)

    def request_task(
        self,
        task: TaskType,
        *,
        input_path: str,
        output_dir: str,
        output_format: str,
    ) -> None:
        if not self._queue_active:
            # 单独提交也按「一项的批次」记账，界面统一显示 (n/共 m 个)。
            self._task_queue = []
            with self._lock:
                self._snap.queue_total = 1
                self._snap.queue_done = 0
                self._snap.queued_tasks = ()
        if not Path(input_path).is_file():
            self._fail("所选音频素材不存在。")
            return
        if output_format not in {"wav", "flac"}:
            self._fail("当前只支持 WAV 或 FLAC 输出。")
            return
        if not self._service_available():
            self._fail("PyMSS 服务尚未启动。")
            return
        try:
            with Path(input_path).open("rb") as stream:
                stream.read(1)
            target_output = Path(output_dir or Path(input_path).parent)
            target_output.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                prefix=".karaoke-pymss-write-",
                suffix=".tmp",
                dir=target_output,
                delete=True,
            ):
                pass
        except OSError as exc:
            self._fail(SourceMessage("输入文件或输出目录不可读写：{exc}", exc=exception_message(exc)))
            return
        self._task_context = {
            "input_path": input_path,
            "output_dir": output_dir or str(Path(input_path).parent),
            "output_format": output_format,
        }
        self._task_cancel = threading.Event()
        self._snap.pending_task = task
        self._progress = TaskProgress(
            title=TASK_SPECS[task].title, stage_index=STAGE_PREPARE
        )
        with self._lock:
            self._rebuild_dependencies()
        dependency = self._snap.dependencies.get(task)
        if dependency is not None and not dependency.ready and dependency.download_bytes:
            self._set_state(ServiceState.MODEL_REQUIRED)
            self.taskProgressChanged.emit(copy.deepcopy(self._progress))
            return
        if dependency is None or not dependency.ready:
            self._fail(dependency.reason if dependency else "任务依赖不可用。")
            return
        self._verify_task_models_then_start(task)

    def _verify_task_models_then_start(self, task: TaskType) -> None:
        client = self._client
        if client is None:
            self._fail("PyMSS 服务连接已断开。")
            return
        external_names = set(self._external_bindings().values())
        model_names = tuple(
            dict.fromkeys(
                step.model
                for step in self._steps_for_task(task)
                if step.model not in external_names
            )
        )
        if not model_names:
            self._start_pipeline(task)
            return
        self._progress.stage_index = STAGE_PREPARE
        self._progress.current_file = "检查任务模型完整性"
        self._set_state(ServiceState.MODEL_LOADING)
        self.taskProgressChanged.emit(copy.deepcopy(self._progress))

        def operation() -> dict[str, bool]:
            status: dict[str, bool] = {}
            for model in model_names:
                if self._task_cancel.is_set():
                    raise InterruptedError("任务模型检查已取消。")
                detail = client.catalog_model(model, source=self._download_source())
                local = detail.get("pymss", {}).get("local", {})
                status[model] = bool(local.get("complete"))
            return status

        def success(status: dict[str, bool]) -> None:
            if self._task_cancel.is_set():
                return
            installed = self._downloaded_model_names()
            for model, complete in status.items():
                if complete:
                    installed.add(model)
                else:
                    installed.discard(model)
            self._save_downloaded_model_names(installed)
            self._persist()
            with self._lock:
                self._rebuild_dependencies()
            dependency = self._snap.dependencies.get(task)
            if dependency is not None and not dependency.ready and dependency.download_bytes:
                self._set_state(ServiceState.MODEL_REQUIRED)
                return
            if dependency is None or not dependency.ready:
                self._fail(dependency.reason if dependency else "任务依赖不可用。")
                return
            self._start_pipeline(task)

        def failure(exc: Exception) -> None:
            if self._task_cancel.is_set():
                self._log("任务模型检查已取消。")
            else:
                self._fail(exc)

        self._submit(operation, success, failure)

    def start_model_download(self) -> None:
        task = self._snap.pending_task
        client = self._client
        if task is None or client is None:
            return
        steps = self._steps_for_task(task)
        if not steps:
            self._fail(
                self._external_stem_problem(task)
                or SourceMessage("无法确定{task}要使用的模型。", task=SourceMessage(TASK_SPECS[task].title))
            )
            return
        external_names = set(self._external_bindings().values())
        installed_names = self._downloaded_model_names()
        downloadable_by_name = {
            step.model: step
            for step in steps
            if step.model not in external_names and step.model not in installed_names
        }
        downloadable = tuple(downloadable_by_name.values())
        total_bytes = sum(step.size_bytes for step in downloadable)
        if not downloadable:
            self._start_pipeline(task)
            return
        self._task_cancel = threading.Event()
        self._snap.download_done = 0
        self._snap.download_total = total_bytes
        self._progress.stage_index = STAGE_DOWNLOAD
        self._progress.show_download = True
        self._progress.download_done = 0
        self._progress.download_total = total_bytes
        self._set_state(ServiceState.MODEL_DOWNLOADING)
        self.taskProgressChanged.emit(copy.deepcopy(self._progress))
        sources = self._download_sources()

        def operation():
            done = 0
            seen: set[str] = set()
            for step in downloadable:
                if step.model in seen:
                    continue
                if self._task_cancel.is_set():
                    raise InterruptedError("模型下载已取消。")
                last_error: Exception | None = None
                for source in sources:
                    if self._task_cancel.is_set():
                        raise InterruptedError("模型下载已取消。")
                    try:
                        detail = client.catalog_model(step.model, source=source)
                        files = detail.get("pymss", {}).get("files", [])
                        urls = [
                            str(item.get("remote_url", "")).strip()
                            for item in files
                            if isinstance(item, dict)
                            and str(item.get("remote_url", "")).strip()
                        ]
                        self._log(f"模型 {step.model} 下载源：{source}")
                        for url in urls:
                            self._log(f"模型 {step.model} 文件：{url}")
                        monitor_stop = threading.Event()
                        model_dir = self._local_model_dir()
                        monitor = None
                        if model_dir is not None:
                            monitor = threading.Thread(
                                target=self._monitor_model_download,
                                kwargs={
                                    "model_dir": model_dir,
                                    "file_names": self._catalog_file_names(files),
                                    "completed_before": done,
                                    "expected_bytes": step.size_bytes,
                                    "total_bytes": total_bytes,
                                    "stopped": monitor_stop,
                                },
                                name=f"pymss-model-progress-{step.model}",
                                daemon=True,
                            )
                            monitor.start()
                        try:
                            client.download_model(
                                step.model,
                                source=source,
                                verify=True,
                                timeout_seconds=1800,
                            )
                        finally:
                            monitor_stop.set()
                            if monitor is not None:
                                monitor.join(timeout=1.0)
                        if self._task_cancel.is_set():
                            raise InterruptedError("模型下载已取消。")
                        self._log(f"模型 {step.model} 已通过 {source} 下载并校验。")
                        last_error = None
                        break
                    except Exception as exc:
                        last_error = exc
                        self._log(f"模型源 {source} 下载失败，正在尝试下一来源：{exc}")
                if last_error is not None:
                    raise last_error
                seen.add(step.model)
                done += step.size_bytes
                self._set_model_download_progress(done, total_bytes)
            return task

        def success(completed_task: TaskType) -> None:
            downloaded_models = self._downloaded_model_names()
            downloaded_models.update(step.model for step in downloadable)
            self._save_downloaded_model_names(downloaded_models)
            self._persist()
            with self._lock:
                self._rebuild_dependencies()
            self._start_pipeline(completed_task)

        def failure(exc: Exception) -> None:
            if self._task_cancel.is_set():
                self._log("模型下载已取消。")
                return
            self._fail(exc)

        self._submit(operation, success, failure, detached=self._external_url)

    def _shareable_stems(self, step: SeparationStep, index: int) -> list[str]:
        """这一步推理时值得顺带保存的输出轨：本步其他轨 + 同批待跑任务第一步要的同模型轨。"""
        wanted = list(step.stems)
        if index == 0:
            for queued in list(self._task_queue):
                queued_steps = self._steps_for_task(queued)
                if queued_steps and queued_steps[0].model == step.model:
                    wanted.extend(queued_steps[0].stems)
        unique: list[str] = []
        for stem in wanted:
            if stem and stem not in unique:
                unique.append(stem)
        return unique

    def _steps_for_task(self, task: TaskType) -> tuple[SeparationStep, ...]:
        binding = self._external_bindings().get(task)
        if not binding:
            return effective_steps(self._settings, task)
        label = TASK_PRESETS[task].steps[-1].output_labels[-1]
        stem = self._external_stem(task, binding)
        if not stem:
            # 不抛异常：依赖计算和后端构造都会走到这里，抛出会让整页报错。
            # 返回空步骤，由任务卡显示原因、提交任务时再明确失败。
            return ()
        return (SeparationStep(binding, (stem,), (label,), 0),)

    def _external_stem_problem(
        self, task: TaskType, registry: ExternalModelRegistry | None = None,
    ) -> str:
        """外部绑定无法确定输出轨时的中文原因；正常时返回空串。"""
        binding = self._external_bindings().get(task)
        if not binding:
            return ""
        stems = self._external_model_stems(binding, registry)
        if choose_stem_for_task(task.value, stems):
            return ""
        declared = "、".join(stems) or SourceMessage("未知")
        return SourceMessage(
            "无法确定该外部模型上要保存哪条输出轨（模型声明的轨：{stems}）。请在设置的「模型与输出轨」里改用其他模型。",
            stems=declared,
        )

    def _external_model_stems(
        self, binding: str, registry: ExternalModelRegistry | None = None,
    ) -> tuple[str, ...]:
        """外部模型在自己配置里声明的输出轨（导入时记录进注册表）。"""
        registry = registry or self._registry()
        if registry is None:
            return ()
        try:
            models = registry.load()["models"]
        except Exception:
            return ()
        for model in models:
            if isinstance(model, dict) and model.get("name") == binding:
                raw = str(model.get("target_stem") or "")
                return tuple(part for part in raw.split("/") if part.strip())
        return ()

    def _external_stem(self, task: TaskType, binding: str) -> str:
        """外部模型上该任务应保存哪条轨。

        绝不能写死 ``vocals`` / ``instrumental``：不同模型的命名各不相同，硬编码会
        直接被服务拒绝（``Invalid stem 'instrumental'. Valid stems: ['other', 'vocals']``）。
        一律在模型实际声明的轨里挑。
        """
        return choose_stem_for_task(task.value, self._external_model_stems(binding))

    def _start_pipeline(self, task: TaskType) -> None:
        client = self._client
        if client is None:
            self._fail("PyMSS 服务连接已断开。")
            return
        self._task_cancel = threading.Event()
        self._progress.show_download = False
        self._progress.show_processing = False
        self._progress.processing_done = 0
        self._progress.processing_total = 0
        self._set_state(ServiceState.MODEL_LOADING)

        def progress(stage: int, model: str = "") -> None:
            self._progress.stage_index = stage
            self._progress.current_file = model
            if stage != STAGE_SEPARATE:
                self._progress.show_processing = False
            self.taskProgressChanged.emit(copy.deepcopy(self._progress))

        def operation():
            context = dict(self._task_context)
            source_path = Path(context["input_path"])
            # 视频先解复用；输出命名仍沿用原素材名，所以 source_path 保持不变。
            audio_path = self._resolve_media_input(source_path, progress)
            output_dir = Path(context["output_dir"])
            output_format = context["output_format"]
            steps = self._steps_for_task(task)
            external_tasks = {
                model_name: bound_task
                for bound_task, model_name in self._external_bindings().items()
            }
            with tempfile.TemporaryDirectory(prefix="karaoke-pymss-") as temporary:
                work = Path(temporary)
                current_input = audio_path
                collected: dict[str, Path] = {}
                for index, step in enumerate(steps):
                    if self._task_cancel.is_set():
                        raise InterruptedError("音频分离已取消。")

                    # 桥接（无 HTTP）：直接交换文件路径，不做 PCM 传输、不生成 ZIP，
                    # 因此也不需要中间结果缓存那一套（缓存存的就是 ZIP）。
                    if hasattr(client, "separate_file"):
                        progress(STAGE_LOAD, step.model)
                        self._snap.current_model = step.model
                        self._emit()
                        progress(STAGE_SEPARATE, step.model)
                        step_out = work / f"step-{index}-out"
                        produced: dict[str, Path] = {}
                        device = str(self._settings.get("device", "auto"))
                        # 第一步读的是原素材，同批其他任务的第一步也一样，可以共用推理；
                        # 后续步骤读的是本任务的中间结果，只在本步骤内共用。
                        input_id = (
                            input_identity(source_path)
                            if index == 0
                            else (str(current_input),)
                        )

                        def shared_key(stem_name: str, _input_id=input_id, _model=step.model):
                            return (_input_id, _model, stem_name, output_format, device)

                        for stem, label in zip(step.stems, step.output_labels):
                            path = self._shared_stems.get(shared_key(stem))
                            if path is not None:
                                self._log(
                                    f"复用同批任务已由 {step.model} 分离出的 {stem} 轨，不再重复推理。"
                                )
                            else:
                                extra_dirs = {
                                    extra: str(self._shared_stems.directory_for(extra))
                                    for extra in self._shareable_stems(step, index)
                                    if extra != stem
                                    and not self._shared_stems.has(shared_key(extra))
                                }
                                extras: dict[str, str] = {}
                                self._set_separation_device("待模型加载后确认")
                                path = client.separate_file(
                                    model=step.model,
                                    stem=stem,
                                    input_path=str(current_input),
                                    output_dir=str(step_out),
                                    output_format=output_format,
                                    device=device,
                                    on_progress=self._set_separation_progress,
                                    on_device=self._set_separation_device,
                                    extra_stems=extra_dirs or None,
                                    extras_out=extras,
                                )
                                for extra, extra_path in extras.items():
                                    self._shared_stems.put(shared_key(extra), Path(extra_path))
                                if extras:
                                    self._log(
                                        f"同一次推理已顺带保存 {'、'.join(sorted(extras))} 轨，"
                                        "同批后续任务将直接复用。"
                                    )
                            produced[stem] = Path(path)
                            if label:
                                collected[label] = Path(path)
                        if index < len(steps) - 1:
                            wanted = (
                                step.input_from_previous
                                or steps[index + 1].input_from_previous
                            )
                            current_input = self._stem_path(produced, wanted)
                        continue

                    cache = self._intermediate_cache() if index < len(steps) - 1 else None
                    cache_metadata = None
                    cached_archive = None
                    if cache is not None:
                        progress(STAGE_PREPARE, "检查可复用的中间结果")
                        try:
                            cache_metadata = self._intermediate_cache_metadata(
                                task, index, step, current_input, output_format
                            )
                            if cache_metadata is not None:
                                cached_archive = cache.lookup(
                                    cache_key(cache_metadata), cancelled=self._task_cancel
                                )
                        except InterruptedError:
                            raise
                        except Exception as exc:
                            self._log(f"中间结果缓存检查失败，改为重新处理：{exc}")

                    if cached_archive is not None:
                        archive = cached_archive
                        self._log(f"已复用 {TASK_SPECS[task].title} 的已校验中间结果。")
                        if index == 0:
                            estimated_output = max(
                                64 * 1024**2,
                                archive.stat().st_size * len(TASK_SPECS[task].output_labels),
                            )
                            if shutil.disk_usage(output_dir).free < estimated_output:
                                raise OSError("输出目录空间不足，无法安全保存分离结果。")
                    else:
                        progress(STAGE_PREPARE, current_input.name)
                        pcm, _duration = prepare_pcm(
                            current_input,
                            work / f"step-{index}-pcm",
                            ffmpeg_dir=self._ffmpeg_dir or None,
                            cancelled=self._task_cancel,
                        )
                        if index == 0:
                            estimated_output = (
                                int(
                                    _duration
                                    * 44100
                                    * 2
                                    * 4
                                    * len(TASK_SPECS[task].output_labels)
                                    * 1.1
                                )
                                + 64 * 1024**2
                            )
                            if shutil.disk_usage(output_dir).free < estimated_output:
                                raise OSError("输出目录空间不足，无法安全保存分离结果。")
                        progress(STAGE_LOAD, step.model)
                        external_task = external_tasks.get(step.model)
                        try:
                            load_result = client.load_model(
                                step.model,
                                source=self._download_source(),
                                inference_params=step.params(),
                            )
                        except Exception as exc:
                            if external_task is not None:
                                raise _ExternalModelLoadFailure(external_task, exc) from exc
                            raise
                        if external_task is not None:
                            registry = self._registry()
                            if registry is not None:
                                registry.mark_verified(external_task)
                        model_card = (
                            load_result.get("model", {})
                            if isinstance(load_result, dict)
                            else {}
                        )
                        loaded_model_id = str(
                            model_card.get("id", "")
                            if isinstance(model_card, dict)
                            else ""
                        ).strip() or step.model
                        if loaded_model_id != step.model:
                            self._log(
                                f"模型 {step.model} 已加载为服务内部 ID：{loaded_model_id}"
                            )
                        self._snap.current_model = loaded_model_id
                        self._emit()
                        progress(STAGE_SEPARATE, step.model)
                        archive = work / f"step-{index}.zip"
                        progress_path = self._separation_progress_path()
                        monitor_stop = threading.Event()
                        monitor = None
                        if progress_path is not None:
                            try:
                                progress_path.unlink(missing_ok=True)
                            except OSError:
                                pass
                            processing_total = max(1, int(_duration + 0.999))
                            self._set_separation_progress(0, processing_total)
                            monitor = threading.Thread(
                                target=self._monitor_separation_progress,
                                args=(progress_path, monitor_stop),
                                name="pymss-separation-progress",
                                daemon=True,
                            )
                            monitor.start()
                        try:
                            client.separate_pcm(
                                pcm,
                                archive,
                                model=loaded_model_id,
                                sample_rate=44100,
                                channels=2,
                                stems=step.stems,
                                output_audio_format=output_format,
                                cancelled=self._task_cancel,
                            )
                            if progress_path is not None:
                                self._set_separation_progress(
                                    processing_total, processing_total
                                )
                        finally:
                            monitor_stop.set()
                            if monitor is not None:
                                monitor.join(timeout=1.0)
                        if cache is not None and cache_metadata is not None:
                            try:
                                cache.store(
                                    cache_key(cache_metadata),
                                    archive,
                                    cache_metadata,
                                    cancelled=self._task_cancel,
                                )
                            except InterruptedError:
                                raise
                            except Exception as exc:
                                self._log(f"中间结果缓存保存失败，本次结果仍会继续输出：{exc}")
                    progress(STAGE_ENCODE, archive.name)
                    labels = {
                        stem: label
                        for stem, label in zip(step.stems, step.output_labels)
                        if label
                    }
                    extracted = extract_result_stems(
                        archive,
                        work / f"step-{index}-out",
                        labels=labels,
                        base_name=f"step-{index}",
                    )
                    for stem, label in zip(step.stems, step.output_labels):
                        if label:
                            collected[label] = self._stem_path(extracted, stem)
                    if index < len(steps) - 1:
                        wanted = step.input_from_previous or steps[index + 1].input_from_previous
                        current_input = self._stem_path(extracted, wanted)
                progress(STAGE_SAVE)
                output_dir.mkdir(parents=True, exist_ok=True)
                return self._publish_outputs(
                    collected,
                    output_dir,
                    source_path.stem,
                    TASK_SPECS[task].output_labels,
                )

        def success(files: list[ResultFile]) -> None:
            self._snap.pending_task = None
            self._snap.download_done = 0
            self._snap.download_total = 0
            self.resultReady.emit(
                TaskResult(
                    task=task,
                    title=TASK_SPECS[task].title,
                    finished_at=time.strftime("%H:%M:%S"),
                    files=files,
                )
            )
            self._log(f"{TASK_SPECS[task].title}完成。")
            if not self._finish_queue_item():
                self._set_ready_state()

        def failure(exc: Exception) -> None:
            if self._task_cancel.is_set():
                self._log("音频分离已取消。")
                return
            if isinstance(exc, _ExternalModelLoadFailure):
                registry = self._registry()
                if registry is not None:
                    registry.mark_unsupported(exc.task, str(exc))
                with self._lock:
                    self._rebuild_dependencies()
                self._log(
                    f"外部模型未通过真实加载验证：{TASK_SPECS[exc.task].title}：{exc}"
                )
                # 终态只改状态不发结果会让等待方永久挂起，补发失败结果
                self._emit_task_failure_result(
                    exc.task, f"外部模型未通过加载验证：{exc}"
                )
                self._set_state(ServiceState.EXTERNAL_MODEL_UNSUPPORTED, error=exception_message(exc))
                return
            if self._progress.stage_index in {STAGE_LOAD, STAGE_SEPARATE}:
                self._diagnose_managed_runtime_failure(exc)
                return
            # 任务级失败只记这一项，队列继续跑剩下的（三个任务相互独立）。
            self._report_task_failure(task, exception_message(exc) or type(exc).__name__)

        self._submit(operation, success, failure, detached=self._external_url)

    @staticmethod
    def _stem_path(outputs: dict[str, Path], stem: str) -> Path:
        wanted = str(stem or "").lower()
        for key, path in outputs.items():
            if key.lower() == wanted:
                return path
        raise ValueError(SourceMessage("PyMSS 结果中缺少所需音轨：{stem}", stem=stem))

    @staticmethod
    def _unique_output_path(source: Path, output_dir: Path, base_name: str) -> Path:
        candidate = output_dir / f"{base_name}{source.suffix.lower()}"
        if candidate.exists():
            for index in range(2, 10000):
                alternative = output_dir / f"{base_name} ({index}){source.suffix.lower()}"
                if not alternative.exists():
                    candidate = alternative
                    break
            else:
                raise FileExistsError("输出目录中存在过多同名音频文件。")
        return candidate

    @classmethod
    def _publish_outputs(
        cls,
        collected: dict[str, Path],
        output_dir: Path,
        source_stem: str,
        labels: tuple[str, ...],
    ) -> list[ResultFile]:
        prepared: list[tuple[str, Path, Path]] = []
        published: list[Path] = []
        try:
            reserved: set[Path] = set()
            for label in labels:
                source = collected.get(label)
                if source is None:
                    raise ValueError(SourceMessage("分离结果中缺少用户输出：{label}", label=label))
                candidate = cls._unique_output_path(
                    source, output_dir, f"{source_stem}_{label}"
                )
                while candidate in reserved:
                    candidate = cls._unique_output_path(
                        source, output_dir, f"{candidate.stem} (2)"
                    )
                reserved.add(candidate)
                partial = candidate.with_suffix(candidate.suffix + ".part")
                prepared.append((label, partial, candidate))
                shutil.copyfile(source, partial)
            for _label, partial, candidate in prepared:
                os.replace(partial, candidate)
                published.append(candidate)
            return [
                ResultFile(str(candidate), label, candidate.stat().st_size)
                for label, _partial, candidate in prepared
            ]
        except Exception:
            for path in published:
                path.unlink(missing_ok=True)
            raise
        finally:
            for _label, partial, _candidate in prepared:
                partial.unlink(missing_ok=True)

    def cancel_task(self) -> None:
        self._task_cancel.set()
        self._snap.pending_task = None
        self._release_demux()
        if self._external_url:
            self._set_ready_state()
            self._log("已请求取消任务；外部服务中的请求可能仍会继续到当前响应结束。")
            return
        self._set_state(ServiceState.SERVICE_STARTING)

        def restart(_stopped=True) -> None:
            if not self._shutdown_requested:
                self.start_service()

        # detached：停止绝不能排在正在跑的分离后面，否则「点了停止要等任务跑完」。
        self._submit(lambda: self._stop_owned_service(2.0), restart, detached=True)
        self._log("已停止当前任务，正在重启 PyMSS 服务。")

    # ---- host shutdown ------------------------------------------------
    def shutdown(self, timeout_ms: int = 5000) -> bool:
        self._health_timer.stop()
        self._cancel_restore()
        self._install_cancel.set()
        self._task_cancel.set()
        self._service_cancel.set()
        self._scan_cancel.set()
        self._probe_cancel.set()
        self._shutdown_requested = True
        self._release_demux()
        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
        stopped = self._stop_owned_service(max(0.5, deadline - time.monotonic()))
        with self._lock:
            futures = tuple(self._futures - self._detached_futures)
        if futures:
            wait(futures, timeout=max(0.0, deadline - time.monotonic()))
        complete = stopped and all(future.done() for future in futures)
        if self._owns_executor:
            self._executor.shutdown(wait=False, cancel_futures=True)
        return complete


__all__ = ["RealSeparationBackend"]
