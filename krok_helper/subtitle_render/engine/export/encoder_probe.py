"""Check whether the user's FFmpeg can actually encode with NVENC.

``ffmpeg -encoders`` lists ``h264_nvenc`` whenever FFmpeg was built with it,
whether or not this machine has an NVIDIA GPU or a driver new enough for the
NVENC API that FFmpeg was compiled against (SDK 13.1 needs driver 610+, which
GeForce 10 and older can never install). A short encode of a few blank frames
gives the real answer, with FFmpeg's own explanation when it fails.

Results are cached on disk under a fingerprint of the FFmpeg binary and the
NVIDIA driver version, so only a new FFmpeg or driver runs the encode again.
Only definite answers are stored: a failure that may pass next time (encoder
sessions in use, out of memory) is kept for this run only and changes nothing.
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
from dataclasses import dataclass
from pathlib import Path

from krok_helper.app_paths import get_settings_path
from krok_helper.ffmpeg import _build_subprocess_kwargs

PROBE_NAME = "nvenc_probe.json"
PROBE_VERSION = 1
PROBE_TIMEOUT_S = 20.0
# Tests turn trial encodes off so that building a window or running an export
# never launches the machine's real FFmpeg; cached results still apply.
PROBES_ENABLED = True

STATUS_OK = "ok"
STATUS_DRIVER_TOO_OLD = "driver_too_old"
STATUS_NO_DEVICE = "no_device"
STATUS_CODEC_UNSUPPORTED = "codec_unsupported"
STATUS_FAILED = "failed"
# Answers that hold until FFmpeg or the driver changes.
DEFINITE_STATUSES = frozenset({STATUS_OK, STATUS_DRIVER_TOO_OLD, STATUS_NO_DEVICE, STATUS_CODEC_UNSUPPORTED})

_NVENC_ENCODERS = {"h264": "h264_nvenc", "hevc": "hevc_nvenc"}
_REQUIRED_DRIVER = re.compile(r"minimum required nvidia driver for nvenc is\s+([0-9][0-9.]*)", re.I)
_API_VERSIONS = re.compile(r"required:\s*([0-9]+\.[0-9]+)\s*found:\s*([0-9]+\.[0-9]+)", re.I)
_NO_DEVICE_MARKERS = (
    "cannot load nvcuda",
    "cannot load libcuda",
    "cannot load nvencodeapi",
    "cannot load libnvidia-encode",
    "no capable devices found",
    "no nvenc capable devices found",
    "no nvidia devices",
    "cuda_error_no_device",
)
_DISPLAY_CLASS_KEY = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


@dataclass(frozen=True)
class NvencProbe:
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


_memory: dict[str, NvencProbe] = {}
_lock = threading.Lock()


def nvidia_driver_version() -> str | None:
    """Installed NVIDIA driver version as NVIDIA writes it (``581.80``), or None."""
    if sys.platform == "win32":
        return _windows_nvidia_driver_version()
    if sys.platform.startswith("linux"):
        try:
            text = Path("/proc/driver/nvidia/version").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        match = re.search(r"Kernel Module(?: for [^ ]+)?\s+([0-9]+\.[0-9]+(?:\.[0-9]+)?)", text)
        return match.group(1) if match else None
    return None


def windows_to_nvidia_version(windows_version: str) -> str | None:
    """``32.0.15.8180`` -> ``581.80``: the last five digits of the last two fields."""
    parts = windows_version.strip().split(".")
    if len(parts) != 4 or not all(part.isdigit() for part in parts):
        return None
    digits = (parts[2] + parts[3].zfill(4))[-5:]
    return f"{int(digits[:3])}.{digits[3:]}"


def _windows_nvidia_driver_version() -> str | None:
    try:
        import winreg
    except ImportError:
        return None
    versions: list[str] = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS_KEY)
    except OSError:
        return None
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
            if "nvidia" in provider.lower():
                converted = windows_to_nvidia_version(version)
                if converted:
                    versions.append(converted)
    # Several NVIDIA adapters share one driver; keep the newest if not.
    return max(versions, key=lambda v: tuple(int(p) for p in v.split(".")), default=None)


def classify_output(output: str, return_code: int | None) -> NvencProbe:
    """Turn the trial encode's exit status and log into a probe result."""
    lowered = output.lower()
    required = _REQUIRED_DRIVER.search(output)
    api = _API_VERSIONS.search(output)
    if "required nvenc api version" in lowered or required:
        return NvencProbe(
            STATUS_DRIVER_TOO_OLD,
            required_driver=required.group(1) if required else None,
            required_api=api.group(1) if api else None,
            found_api=api.group(2) if api else None,
            detail=_detail(output),
        )
    if any(marker in lowered for marker in _NO_DEVICE_MARKERS):
        return NvencProbe(STATUS_NO_DEVICE, detail=_detail(output))
    if "codec not supported" in lowered:
        return NvencProbe(STATUS_CODEC_UNSUPPORTED, detail=_detail(output))
    if return_code == 0:
        return NvencProbe(STATUS_OK)
    return NvencProbe(STATUS_FAILED, detail=_detail(output))


def _detail(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return "\n".join(lines[-6:])


def _fingerprint(ffmpeg_path: str, codec: str, driver: str | None) -> str | None:
    try:
        resolved = Path(ffmpeg_path).resolve()
        stat = resolved.stat()
    except OSError:
        return None
    identity = (PROBE_VERSION, str(resolved), stat.st_size, stat.st_mtime_ns, driver, codec)
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()


def _probe_path() -> Path:
    return get_settings_path().parent / PROBE_NAME


def _read_records() -> dict:
    try:
        records = json.loads(_probe_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return records if isinstance(records, dict) else {}


def _from_record(record: object, driver: str | None) -> NvencProbe | None:
    if not isinstance(record, dict) or record.get("status") not in DEFINITE_STATUSES:
        return None
    text = lambda key: record.get(key) if isinstance(record.get(key), str) else None  # noqa: E731
    return NvencProbe(
        record["status"],
        required_driver=text("required_driver"),
        required_api=text("required_api"),
        found_api=text("found_api"),
        driver_version=driver,
        detail=text("detail") or "",
    )


def _store(key: str, result: NvencProbe) -> None:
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
    except OSError:
        pass
    finally:
        pending.unlink(missing_ok=True)


def cached_nvenc_probe(ffmpeg_path: str, codec: str = "h264") -> NvencProbe | None:
    """The known result for this FFmpeg and driver, without running FFmpeg.

    Cheap enough for the GUI thread: one file stat, a registry read and a
    small JSON file.
    """
    driver = nvidia_driver_version()
    key = _fingerprint(ffmpeg_path, codec, driver)
    if key is None:
        return None
    with _lock:
        if key in _memory:
            return _memory[key]
    result = _from_record(_read_records().get(key), driver)
    if result is not None:
        with _lock:
            _memory[key] = result
    return result


def probe_nvenc(ffmpeg_path: str, codec: str = "h264") -> NvencProbe | None:
    """Return the cached result, or run a trial encode of a few blank frames.

    Blocks for up to about a second on a cache miss; never call it on the GUI
    thread. Returns None when the FFmpeg binary cannot be found.
    """
    cached = cached_nvenc_probe(ffmpeg_path, codec)
    if cached is not None or not PROBES_ENABLED:
        return cached
    driver = nvidia_driver_version()
    key = _fingerprint(ffmpeg_path, codec, driver)
    if key is None:
        return None
    encoder = _NVENC_ENCODERS.get(codec, _NVENC_ENCODERS["h264"])
    command = [
        ffmpeg_path, "-hide_banner", "-nostdin", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30",
        "-frames:v", "3", "-pix_fmt", "yuv420p", "-c:v", encoder, "-f", "null", "-",
    ]
    try:
        completed = subprocess.run(
            command, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=PROBE_TIMEOUT_S,
            **_build_subprocess_kwargs(),
        )
        result = classify_output(completed.stdout or "", completed.returncode)
    except subprocess.TimeoutExpired:
        result = NvencProbe(STATUS_FAILED, detail="timeout")
    except OSError as exc:
        result = NvencProbe(STATUS_FAILED, detail=str(exc))
    result = NvencProbe(result.status, result.required_driver, result.required_api,
                        result.found_api, driver, result.detail)
    with _lock:
        _memory[key] = result
    if result.status in DEFINITE_STATUSES:
        _store(key, result)
    return result


def nvenc_definitely_unusable(ffmpeg_path: str, codec: str = "h264") -> bool:
    """True only when a trial encode showed NVENC cannot work here."""
    result = cached_nvenc_probe(ffmpeg_path, codec)
    return result is not None and result.definitely_unusable


# User-facing explanations (Chinese source text; RenderWorkflow and
# RenderWindow catalogs carry the translations).
NVENC_DRIVER_TOO_OLD = (
    "当前 FFmpeg 的 NVENC 需要 NVIDIA 驱动 {required} 或更新，本机驱动是 {current}。"
    "请升级显卡驱动；显卡装不上这么新的驱动时（如 GTX 10 系及更早），请换用较旧的 FFmpeg 或改用 CPU 编码。"
)
NVENC_DRIVER_TOO_OLD_REQUIRED = (
    "当前 FFmpeg 的 NVENC 需要 NVIDIA 驱动 {required} 或更新，本机驱动版本不够。"
    "请升级显卡驱动；显卡装不上这么新的驱动时（如 GTX 10 系及更早），请换用较旧的 FFmpeg 或改用 CPU 编码。"
)
NVENC_DRIVER_TOO_OLD_GENERIC = (
    "本机 NVIDIA 驱动太旧，当前 FFmpeg 的 NVENC 无法使用。请升级显卡驱动，或换用较旧的 FFmpeg，或改用 CPU 编码。"
)
NVENC_NO_DEVICE = "未检测到可用的 NVIDIA 显卡，NVENC 无法使用。"
NVENC_CODEC_UNSUPPORTED = "本机 NVIDIA 显卡的 NVENC 不支持 {codec} 编码。"


def nvenc_problem(probe: NvencProbe | None, codec: str = "h264") -> tuple[str, dict[str, str]] | None:
    """(source template, fields) explaining why NVENC cannot run, or None."""
    if probe is None or not probe.definitely_unusable:
        return None
    if probe.status == STATUS_DRIVER_TOO_OLD:
        if probe.required_driver and probe.driver_version:
            return NVENC_DRIVER_TOO_OLD, {"required": probe.required_driver, "current": probe.driver_version}
        if probe.required_driver:
            return NVENC_DRIVER_TOO_OLD_REQUIRED, {"required": probe.required_driver}
        return NVENC_DRIVER_TOO_OLD_GENERIC, {}
    if probe.status == STATUS_CODEC_UNSUPPORTED:
        return NVENC_CODEC_UNSUPPORTED, {"codec": "H.265 (HEVC)" if codec == "hevc" else "H.264 (AVC)"}
    return NVENC_NO_DEVICE, {}


def clear_memory_cache() -> None:
    with _lock:
        _memory.clear()
