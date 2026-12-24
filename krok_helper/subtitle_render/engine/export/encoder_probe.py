"""Check whether the user's FFmpeg can actually encode with NVENC, QSV, AMF or Media Foundation.

``ffmpeg -encoders`` lists ``h264_nvenc``, ``h264_qsv`` and ``h264_amf``
whenever FFmpeg was built with them, which common Windows builds always are,
whether or not this machine has that vendor's GPU or a driver new enough for
the API FFmpeg was compiled against (NVENC SDK 13.1 needs driver 610+, which
GeForce 10 and older can never install). A short encode of a few blank frames
gives the real answer, with FFmpeg's own explanation when it fails.

Results are cached on disk under a fingerprint of the FFmpeg binary and the
installed display drivers, so only a new FFmpeg, GPU or driver runs the
encode again. Only definite answers are stored: a failure that may pass next
time (encoder sessions in use, out of memory) is kept for this run only and
changes nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from krok_helper.app_paths import get_settings_path
from krok_helper.ffmpeg import _build_subprocess_kwargs

PROBE_NAME = "encoder_probe.json"
_LEGACY_PROBE_NAME = "nvenc_probe.json"
PROBE_VERSION = 2
PROBE_TIMEOUT_S = 20.0
# Tests turn trial encodes off so that building a window or running an export
# never launches the machine's real FFmpeg; cached results still apply.
PROBES_ENABLED = True

KIND_NVENC = "nvenc"
KIND_QSV = "qsv"
KIND_AMF = "amf"
KIND_MEDIAFOUNDATION = "mediafoundation"
KINDS = (KIND_NVENC, KIND_QSV, KIND_AMF, KIND_MEDIAFOUNDATION)
KIND_LABELS = {KIND_NVENC: "NVENC", KIND_QSV: "Intel QSV", KIND_AMF: "AMD AMF",
               KIND_MEDIAFOUNDATION: "Snapdragon Media Foundation"}

STATUS_OK = "ok"
STATUS_DRIVER_TOO_OLD = "driver_too_old"
STATUS_NO_DEVICE = "no_device"
STATUS_CODEC_UNSUPPORTED = "codec_unsupported"
STATUS_FAILED = "failed"
# Answers that hold until FFmpeg or the drivers change.
DEFINITE_STATUSES = frozenset({STATUS_OK, STATUS_DRIVER_TOO_OLD, STATUS_NO_DEVICE, STATUS_CODEC_UNSUPPORTED})

_ENCODERS = {
    KIND_NVENC: {"h264": "h264_nvenc", "hevc": "hevc_nvenc"},
    KIND_QSV: {"h264": "h264_qsv", "hevc": "hevc_qsv"},
    KIND_AMF: {"h264": "h264_amf", "hevc": "hevc_amf"},
    KIND_MEDIAFOUNDATION: {"h264": "h264_mf", "hevc": "hevc_mf"},
}
# Media Foundation must be told to use hardware, and Snapdragon takes NV12 only.
_TRIAL_OPTIONS = {KIND_MEDIAFOUNDATION: ("nv12", ("-hw_encoding", "1"))}
_REQUIRED_DRIVER = re.compile(r"minimum required nvidia driver for nvenc is\s+([0-9][0-9.]*)", re.I)
_API_VERSIONS = re.compile(r"required:\s*([0-9]+\.[0-9]+)\s*found:\s*([0-9]+\.[0-9]+)", re.I)
# Lower-cased, whitespace-collapsed fragments of FFmpeg's own log lines.
_NO_DEVICE_MARKERS = {
    KIND_NVENC: (
        "cannot load nvcuda",
        "cannot load libcuda",
        "cannot load nvencodeapi",
        "cannot load libnvidia-encode",
        "no capable devices found",
        "no nvenc capable devices found",
        "no nvidia devices",
        "cuda_error_no_device",
    ),
    # libavcodec/qsv.c: no Intel GPU or media runtime to open a session on.
    KIND_QSV: (
        "error creating a mfx session",
        "error creating a mfx loader",
        "error initializing a mfx session",
        "error initializing an internal mfx session",
    ),
    # libavutil/hwcontext_amf.c and older amfenc.c: no AMD driver or GPU.
    KIND_AMF: (
        "failed to find function",
        "createcontext() failed",
        "createcontext1() failed",
        "failed to create hardware device context (amf)",
        "amf via vulkan is not supported",
        "failed to initialize amf via vulkan",
        "amf failed to initialise on the given vulkan device",
    ),
    # libavcodec/mfenc.c: no hardware encoder is registered for this codec.
    KIND_MEDIAFOUNDATION: ("could not find any mft for the given media type",),
}
_AMF_DLL_MISSING = re.compile(r"dll \S+ failed to open")
_CODEC_UNSUPPORTED_MARKERS = {
    KIND_NVENC: ("codec not supported",),
    KIND_QSV: ("current codec type is unsupported", "current profile is unsupported"),
    # amfenc.c names the missing encoder component, e.g. AMFVideoEncoder_HEVC.
    KIND_AMF: ("createcomponent(",),
    KIND_MEDIAFOUNDATION: (),
}
_DISPLAY_CLASS_KEY = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


@dataclass(frozen=True)
class EncoderProbe:
    kind: str
    status: str
    required_driver: str | None = None
    required_api: str | None = None
    found_api: str | None = None
    driver_version: str | None = None
    detail: str = ""

    @property
    def usable(self) -> bool:
        return self.status == STATUS_OK

    @property
    def definitely_unusable(self) -> bool:
        return self.status in DEFINITE_STATUSES and self.status != STATUS_OK


_memory: dict[str, EncoderProbe] = {}
_lock = threading.Lock()


def display_adapters() -> list[tuple[str, str]]:
    """(provider, driver version) of each installed display adapter."""
    if sys.platform == "win32":
        return _windows_display_adapters()
    nvidia = _linux_nvidia_driver_version()
    return [("NVIDIA", nvidia)] if nvidia else []


def nvidia_driver_version() -> str | None:
    """Installed NVIDIA driver version as NVIDIA writes it (``581.80``), or None."""
    if sys.platform == "win32":
        versions = [
            converted
            for provider, version in _windows_display_adapters()
            if "nvidia" in provider.lower() and (converted := windows_to_nvidia_version(version))
        ]
        # Several NVIDIA adapters share one driver; keep the newest if not.
        return max(versions, key=lambda v: tuple(int(p) for p in v.split(".")), default=None)
    return _linux_nvidia_driver_version()


def _linux_nvidia_driver_version() -> str | None:
    if not sys.platform.startswith("linux"):
        return None
    try:
        text = Path("/proc/driver/nvidia/version").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r"Kernel Module(?: for [^ ]+)?\s+([0-9]+\.[0-9]+(?:\.[0-9]+)?)", text)
    return match.group(1) if match else None


def windows_to_nvidia_version(windows_version: str) -> str | None:
    """``32.0.15.8180`` -> ``581.80``: the last five digits of the last two fields."""
    parts = windows_version.strip().split(".")
    if len(parts) != 4 or not all(part.isdigit() for part in parts):
        return None
    digits = (parts[2] + parts[3].zfill(4))[-5:]
    return f"{int(digits[:3])}.{digits[3:]}"


def _windows_display_adapters() -> list[tuple[str, str]]:
    try:
        import winreg
    except ImportError:
        return []
    adapters: list[tuple[str, str]] = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS_KEY)
    except OSError:
        return []
    with root:
        index = 0
        while True:
            try:
                name = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1
            if not name.isdigit():
                continue
            try:
                with winreg.OpenKey(root, name) as adapter:
                    provider = str(winreg.QueryValueEx(adapter, "ProviderName")[0])
                    version = str(winreg.QueryValueEx(adapter, "DriverVersion")[0])
            except OSError:
                continue
            adapters.append((provider, version))
    return adapters


VENDOR_NVIDIA = "nvidia"
VENDOR_AMD = "amd"
VENDOR_INTEL = "intel"
VENDOR_QUALCOMM = "qualcomm"
# Adreno is not a PCI device: DXGI reports the ACPI vendor "QCOM" instead.
_PCI_VENDORS = {0x10DE: VENDOR_NVIDIA, 0x1002: VENDOR_AMD, 0x8086: VENDOR_INTEL, 0x4D4F4351: VENDOR_QUALCOMM}
_DXGI_ADAPTER_FLAG_SOFTWARE = 2


_gpus: tuple[tuple[str, str], ...] | None = None


def present_gpus() -> tuple[tuple[str, str], ...]:
    """(vendor, name) of each GPU actually in this machine, Windows only.

    Asks DXGI rather than the registry, which keeps entries for cards that
    were removed. Takes 10-20 ms once per run, so the GUI asks only after
    startup has settled.
    """
    global _gpus
    with _lock:
        if _gpus is not None:
            return _gpus
    gpus: tuple[tuple[str, str], ...] = ()
    if sys.platform == "win32":
        try:
            gpus = _dxgi_gpus()
        except (OSError, AttributeError, ValueError):
            gpus = ()
    with _lock:
        _gpus = gpus
    return gpus


def known_present_gpus() -> tuple[tuple[str, str], ...] | None:
    """The GPUs once :func:`present_gpus` has run, else None; never detects."""
    with _lock:
        return _gpus


def _dxgi_gpus() -> tuple[tuple[str, str], ...]:
    return tuple(dict.fromkeys((vendor, name) for vendor, name, _, _ in _dxgi_adapters()))


def _dxgi_adapters() -> tuple[tuple[str, str, int, str], ...]:
    """Hardware adapters with their dedicated capacity and performance counter LUID."""
    import ctypes

    class Guid(ctypes.Structure):
        _fields_ = [("data1", ctypes.c_uint32), ("data2", ctypes.c_uint16),
                    ("data3", ctypes.c_uint16), ("data4", ctypes.c_ubyte * 8)]

    class AdapterDesc1(ctypes.Structure):
        _fields_ = [
            ("description", ctypes.c_wchar * 128), ("vendor_id", ctypes.c_uint),
            ("device_id", ctypes.c_uint), ("subsys_id", ctypes.c_uint), ("revision", ctypes.c_uint),
            ("dedicated_video_memory", ctypes.c_size_t), ("dedicated_system_memory", ctypes.c_size_t),
            ("shared_system_memory", ctypes.c_size_t), ("luid_low", ctypes.c_uint32),
            ("luid_high", ctypes.c_int32), ("flags", ctypes.c_uint),
        ]

    def method(obj: ctypes.c_void_p, index: int, *argtypes):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(table[index])

    iid_factory1 = Guid(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
    factory = ctypes.c_void_p()
    if ctypes.WinDLL("dxgi").CreateDXGIFactory1(ctypes.byref(iid_factory1), ctypes.byref(factory)) != 0:
        return ()
    gpus: list[tuple[str, str, int, str]] = []
    try:
        enum_adapters1 = method(factory, 12, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))
        for index in range(64):
            adapter = ctypes.c_void_p()
            result = enum_adapters1(factory, index, ctypes.byref(adapter))
            if result != 0:  # DXGI_ERROR_NOT_FOUND past the last adapter
                break
            try:
                desc = AdapterDesc1()
                if method(adapter, 10, ctypes.POINTER(AdapterDesc1))(adapter, ctypes.byref(desc)) != 0:
                    continue
            finally:
                method(adapter, 2)(adapter)
            vendor = _PCI_VENDORS.get(desc.vendor_id)
            if vendor is None or desc.flags & _DXGI_ADAPTER_FLAG_SOFTWARE:
                continue
            # One adapter shows up once per output on some laptops.
            luid = f"luid_0x{desc.luid_high & 0xffffffff:08x}_0x{desc.luid_low:08x}"
            entry = (vendor, desc.description.strip(), desc.dedicated_video_memory, luid)
            if entry not in gpus:
                gpus.append(entry)
    finally:
        method(factory, 2)(factory)
    return tuple(gpus)


def classify_output(kind: str, output: str, return_code: int | None) -> EncoderProbe:
    """Turn the trial encode's exit status and log into a probe result."""
    lowered = " ".join(output.lower().split())
    if kind == KIND_NVENC:
        required = _REQUIRED_DRIVER.search(output)
        api = _API_VERSIONS.search(output)
        if "required nvenc api version" in lowered or required:
            return EncoderProbe(
                kind,
                STATUS_DRIVER_TOO_OLD,
                required_driver=required.group(1) if required else None,
                required_api=api.group(1) if api else None,
                found_api=api.group(2) if api else None,
                detail=_detail(output),
            )
    if return_code == 0:
        return EncoderProbe(kind, STATUS_OK)
    if any(marker in lowered for marker in _NO_DEVICE_MARKERS[kind]) or (
        kind == KIND_AMF and _AMF_DLL_MISSING.search(lowered)
    ):
        return EncoderProbe(kind, STATUS_NO_DEVICE, detail=_detail(output))
    if any(marker in lowered for marker in _CODEC_UNSUPPORTED_MARKERS[kind]):
        return EncoderProbe(kind, STATUS_CODEC_UNSUPPORTED, detail=_detail(output))
    return EncoderProbe(kind, STATUS_FAILED, detail=_detail(output))


def _detail(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return "\n".join(lines[-6:])


def _fingerprint(ffmpeg_path: str, kind: str, codec: str, adapters: list[tuple[str, str]]) -> str | None:
    try:
        resolved = Path(ffmpeg_path).resolve()
        stat = resolved.stat()
    except OSError:
        return None
    identity = (
        PROBE_VERSION, str(resolved), stat.st_size, stat.st_mtime_ns,
        sorted(adapters), kind, codec,
    )
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()


def _probe_path() -> Path:
    return get_settings_path().parent / PROBE_NAME


def _read_records() -> dict:
    try:
        records = json.loads(_probe_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return records if isinstance(records, dict) else {}


def _from_record(kind: str, record: object, driver: str | None) -> EncoderProbe | None:
    if not isinstance(record, dict) or record.get("status") not in DEFINITE_STATUSES:
        return None
    text = lambda key: record.get(key) if isinstance(record.get(key), str) else None  # noqa: E731
    return EncoderProbe(
        kind,
        record["status"],
        required_driver=text("required_driver"),
        required_api=text("required_api"),
        found_api=text("found_api"),
        driver_version=driver,
        detail=text("detail") or "",
    )


def _store(key: str, result: EncoderProbe) -> None:
    path = _probe_path()
    records = _read_records()
    records[key] = {
        "status": result.status,
        "required_driver": result.required_driver,
        "required_api": result.required_api,
        "found_api": result.found_api,
        "detail": result.detail,
    }
    pending = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        pending.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        os.replace(pending, path)
        # 4.x builds before QSV/AMF probing kept NVENC results here.
        (path.parent / _LEGACY_PROBE_NAME).unlink(missing_ok=True)
    except OSError:
        pass
    finally:
        pending.unlink(missing_ok=True)


def _driver_for(kind: str) -> str | None:
    return nvidia_driver_version() if kind == KIND_NVENC else None


def cached_probe(ffmpeg_path: str, kind: str, codec: str = "h264") -> EncoderProbe | None:
    """The known result for this FFmpeg and these drivers, without running FFmpeg.

    Cheap enough for the GUI thread: one file stat, a registry read and a
    small JSON file.
    """
    key = _fingerprint(ffmpeg_path, kind, codec, display_adapters())
    if key is None:
        return None
    with _lock:
        if key in _memory:
            return _memory[key]
    result = _from_record(kind, _read_records().get(key), _driver_for(kind))
    if result is not None:
        with _lock:
            _memory[key] = result
    return result


def run_probe(
    ffmpeg_path: str, kind: str, codec: str = "h264", *, retry_failed: bool = False,
) -> EncoderProbe | None:
    """Return the cached result, or run a trial encode of a few blank frames.

    Blocks for up to about a second on a cache miss; never call it on the GUI
    thread. Returns None when the FFmpeg binary cannot be found. An explicit
    installation retry may rerun one transient failure; definite answers and
    ordinary cache lookups keep their existing behavior.
    """
    cached = cached_probe(ffmpeg_path, kind, codec)
    if cached is not None and (not retry_failed or cached.status != STATUS_FAILED):
        return cached
    if not PROBES_ENABLED:
        return cached
    key = _fingerprint(ffmpeg_path, kind, codec, display_adapters())
    if key is None:
        return None
    encoders = _ENCODERS[kind]
    pixel_format, options = _TRIAL_OPTIONS.get(kind, ("yuv420p", ()))
    command = [
        ffmpeg_path, "-hide_banner", "-nostdin", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30",
        "-frames:v", "3", "-pix_fmt", pixel_format, "-c:v", encoders.get(codec, encoders["h264"]), *options,
        "-f", "null", "-",
    ]
    try:
        completed = subprocess.run(
            command, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=PROBE_TIMEOUT_S,
            **_build_subprocess_kwargs(),
        )
        result = classify_output(kind, completed.stdout or "", completed.returncode)
    except subprocess.TimeoutExpired:
        result = EncoderProbe(kind, STATUS_FAILED, detail="timeout")
    except OSError as exc:
        result = EncoderProbe(kind, STATUS_FAILED, detail=str(exc))
    result = replace(result, driver_version=_driver_for(kind))
    with _lock:
        _memory[key] = result
    if result.status in DEFINITE_STATUSES:
        _store(key, result)
    return result


def definitely_unusable(ffmpeg_path: str, kind: str, codec: str = "h264") -> bool:
    """True only when a trial encode showed this encoder cannot work here."""
    result = cached_probe(ffmpeg_path, kind, codec)
    return result is not None and result.definitely_unusable


# User-facing explanations (Chinese source text; RenderWorkflow and
# RenderWindow catalogs carry the translations).
NVENC_DRIVER_TOO_OLD = (
    "当前 FFmpeg 的 NVENC 需要 NVIDIA 驱动 {required} 或更新，本机驱动是 {current}。"
    "请升级显卡驱动；无法升级时，Windows 用户可在「全局设置 → 工具 → FFmpeg」执行一键安装，自动获取兼容副本，或改用 CPU 编码。"
)
NVENC_DRIVER_TOO_OLD_REQUIRED = (
    "当前 FFmpeg 的 NVENC 需要 NVIDIA 驱动 {required} 或更新，本机驱动版本不够。"
    "请升级显卡驱动；无法升级时，Windows 用户可在「全局设置 → 工具 → FFmpeg」执行一键安装，自动获取兼容副本，或改用 CPU 编码。"
)
NVENC_DRIVER_TOO_OLD_GENERIC = (
    "本机 NVIDIA 驱动太旧，当前 FFmpeg 的 NVENC 无法使用。请升级显卡驱动；无法升级时，Windows 用户可在「全局设置 → 工具 → FFmpeg」执行一键安装，自动获取兼容副本，或改用 CPU 编码。"
)
NVENC_NO_DEVICE = "未检测到可用的 NVIDIA 显卡，NVENC 无法使用。"
NVENC_CODEC_UNSUPPORTED = "本机 NVIDIA 显卡的 NVENC 不支持 {codec} 编码。"
QSV_NO_DEVICE = "未检测到可用的 Intel 核显或显卡，Intel QSV 无法使用。"
QSV_CODEC_UNSUPPORTED = "本机 Intel 显卡的 QSV 不支持 {codec} 编码。"
AMF_NO_DEVICE = "未检测到可用的 AMD 显卡或核显，AMD AMF 无法使用。"
AMF_CODEC_UNSUPPORTED = "本机 AMD 显卡的 AMF 不支持 {codec} 编码。"
MEDIAFOUNDATION_NO_DEVICE = "未检测到可用的硬件编码器，Media Foundation 无法使用。"
# A GPU is in the machine but automatic encoding does not use it.
GPU_UNUSED = "检测到 {gpu}，但自动硬编没有用它，改用了 {encoder}。"
GPU_UNUSED_CPU = "检测到 {gpu}，但自动硬编没有用它，改用了 CPU 编码。"
GPU_ENCODER_NO_DEVICE = "当前 FFmpeg 无法通过 {encoder} 使用这块显卡，通常是显卡驱动没装好，请重装或更新显卡驱动后再试。"
GPU_ENCODER_NOT_IN_FFMPEG = "当前 FFmpeg 没有编入 {encoder}，换用带 {encoder} 的 FFmpeg 才能用这块显卡编码。"
GPU_ENCODER_CHOOSE = "要用这块显卡编码，请在编码器里手动选 {encoder}。"

_NO_DEVICE_TEXT = {KIND_NVENC: NVENC_NO_DEVICE, KIND_QSV: QSV_NO_DEVICE, KIND_AMF: AMF_NO_DEVICE,
                   KIND_MEDIAFOUNDATION: MEDIAFOUNDATION_NO_DEVICE}
_CODEC_UNSUPPORTED_TEXT = {
    KIND_NVENC: NVENC_CODEC_UNSUPPORTED,
    KIND_QSV: QSV_CODEC_UNSUPPORTED,
    KIND_AMF: AMF_CODEC_UNSUPPORTED,
}


def encoder_problem(probe: EncoderProbe | None, codec: str = "h264") -> tuple[str, dict[str, str]] | None:
    """(source template, fields) explaining why the encoder cannot run, or None."""
    if probe is None or not probe.definitely_unusable:
        return None
    if probe.status == STATUS_DRIVER_TOO_OLD:
        if probe.required_driver and probe.driver_version:
            return NVENC_DRIVER_TOO_OLD, {"required": probe.required_driver, "current": probe.driver_version}
        if probe.required_driver:
            return NVENC_DRIVER_TOO_OLD_REQUIRED, {"required": probe.required_driver}
        return NVENC_DRIVER_TOO_OLD_GENERIC, {}
    if probe.status == STATUS_CODEC_UNSUPPORTED:
        label = "H.265 (HEVC)" if codec == "hevc" else "H.264 (AVC)"
        return _CODEC_UNSUPPORTED_TEXT[probe.kind], {"codec": label}
    return _NO_DEVICE_TEXT[probe.kind], {}


def clear_memory_cache() -> None:
    with _lock:
        _memory.clear()
