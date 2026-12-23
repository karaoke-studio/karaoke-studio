"""音频可视化特征的解码与磁盘缓存。

缓存键由音频**内容**摘要、分析参数和格式/算法版本组成，不用路径或修改时间：
同一首歌换了位置仍命中，内容被替换则必然重新分析。结果文件原子写入，供预览
与导出共用；IR 引用文件路径和它的 sha256，sidecar 读入时校验。

每写入一个新文件就检查总量，超过上限时从最久没用的删起。文件的修改时间记作最近
一次使用的时间。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from krok_helper.errors import MissingMediaToolError, ProcessingError
from krok_helper.ffmpeg import _build_subprocess_kwargs
from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.domain.audio_visualizer import VisualizerAnalysisParams
from krok_helper.subtitle_render.engine.visualizer import analysis
from krok_helper.subtitle_render.engine.visualizer.feature_file import (
    FORMAT_VERSION,
    FeatureFileError,
    encode_features,
    read_feature_header,
)

ANALYSIS_VERSION = 7
"""分析算法版本；改动 ``analysis`` 的任何常量或算法都要递增，使旧缓存失效。"""

CACHE_DIR_NAME = "audio-visualizer"
FEATURE_SUFFIX = ".lkvz"

CACHE_MAX_BYTES = 500 * 1024 * 1024
CACHE_KEEP_SECONDS = 24 * 60 * 60
"""这段时间内用过的文件不删：另一个正在运行的 Lin-K 可能还要读它。"""

_OWN_FILE = re.compile(r"[0-9a-f]{64}(\.lkvz|.*\.tmp)")
_used_by_this_process: set[Path] = set()
"""打开着的工程一直引用这些文件，预览重建时 sidecar 会再读一次。"""

Decoder = Callable[[Path, int], np.ndarray]


@dataclass(frozen=True)
class VisualizerFeatureFile:
    """已就绪的特征文件：IR 只需要路径、内容摘要与文件头信息。"""

    path: Path
    sha256: str
    frame_count: int
    band_count: int
    rate: int
    duration_ms: int


def default_cache_dir() -> Path:
    from krok_helper.app_paths import cache_dir

    return cache_dir(CACHE_DIR_NAME)


def file_sha256(path: Path, *, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def feature_cache_key(audio_digest: str, params: VisualizerAnalysisParams) -> str:
    identity = {
        "audio": audio_digest,
        "params": params.identity(),
        "rate": analysis.ANALYSIS_RATE,
        "sample_rate": analysis.ANALYSIS_SAMPLE_RATE,
        "analysis_version": ANALYSIS_VERSION,
        "format_version": FORMAT_VERSION,
    }
    text = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def decode_command(ffmpeg_path: str, audio_path: Path, sample_rate: int) -> list[str]:
    """把首条音轨解码成单声道 32 位浮点 PCM（视频文件同样适用）。"""
    return [
        ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        "-i",
        str(audio_path),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "f32le",
        "pipe:1",
    ]


def ffmpeg_decoder(ffmpeg_path: str) -> Decoder:
    def decode(audio_path: Path, sample_rate: int) -> np.ndarray:
        try:
            completed = subprocess.run(
                decode_command(ffmpeg_path, audio_path, sample_rate),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                **_build_subprocess_kwargs(),
            )
        except FileNotFoundError as exc:
            raise MissingMediaToolError("ffmpeg") from exc
        if completed.returncode != 0:
            detail = completed.stderr.decode("utf-8", errors="replace").strip()
            raise ProcessingError(
                SourceMessage("音频可视化解码失败：{detail}", detail=detail or completed.returncode)
            )
        return np.frombuffer(completed.stdout, dtype="<f4")

    return decode


def _describe(path: Path, sha256: str) -> VisualizerFeatureFile:
    header = read_feature_header(path)
    return VisualizerFeatureFile(
        path=path,
        sha256=sha256,
        frame_count=int(header["frame_count"]),
        band_count=int(header["band_count"]),
        rate=int(header["rate"]),
        duration_ms=int(header["duration_ms"]),
    )


def _write_atomically(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=target.stem, suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        try:
            os.replace(temporary, target)
        except PermissionError:
            # Windows 上另一个进程刚写好并正在读取同名文件时不能替换；内容相同，用它即可。
            if not target.is_file() or target.read_bytes() != data:
                raise
            os.unlink(temporary)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _touch(path: Path) -> None:
    try:
        os.utime(path)
    except OSError:
        pass


def prune_cache(
    directory: Path, *, max_bytes: int = CACHE_MAX_BYTES, keep_seconds: float = CACHE_KEEP_SECONDS
) -> None:
    """总量超过 ``max_bytes`` 时删最久没用的特征文件；正在用的和最近用过的始终保留。

    只处理本模块自己命名的文件；删不掉的（例如正被读取）留到下次，不影响分析结果。
    """
    entries: list[tuple[float, int, Path]] = []
    try:
        for path in directory.iterdir():
            if not _OWN_FILE.fullmatch(path.name):
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            entries.append((info.st_mtime, info.st_size, path))
    except OSError:
        return
    total = sum(size for _used, size, _path in entries)
    expired = time.time() - keep_seconds
    for used, size, path in sorted(entries):
        if used > expired:
            break
        # 写到一半就中断留下的临时文件不会再有人用，不论总量都删。
        leftover = path.suffix == ".tmp"
        if path in _used_by_this_process or (total <= max_bytes and not leftover):
            continue
        try:
            path.unlink()
        except OSError:
            continue
        total -= size


def load_or_analyze(
    audio_path: Path,
    params: VisualizerAnalysisParams,
    *,
    decoder: Decoder,
    cache_dir: Optional[Path] = None,
) -> VisualizerFeatureFile:
    """返回该音频的特征文件；缓存命中时不解码，损坏的缓存会被重新生成。"""
    audio_path = Path(audio_path)
    if not audio_path.is_file():
        raise ProcessingError(SourceMessage("找不到用于音频可视化的音频：{path}", path=audio_path))
    directory = Path(cache_dir) if cache_dir is not None else default_cache_dir()
    key = feature_cache_key(file_sha256(audio_path), params)
    target = directory / f"{key}{FEATURE_SUFFIX}"
    _used_by_this_process.add(target)
    if target.is_file():
        _touch(target)
        try:
            return _describe(target, file_sha256(target))
        except (OSError, FeatureFileError):
            pass
    samples = decoder(audio_path, analysis.ANALYSIS_SAMPLE_RATE)
    if samples.size == 0:
        raise ProcessingError(SourceMessage("音频可视化的音频没有可用的声音：{path}", path=audio_path))
    features = analysis.analyze_samples(samples, analysis.ANALYSIS_SAMPLE_RATE, params)
    data = encode_features(features)
    _write_atomically(target, data)
    prune_cache(directory)
    return _describe(target, hashlib.sha256(data).hexdigest())


__all__ = [
    "ANALYSIS_VERSION",
    "VisualizerFeatureFile",
    "decode_command",
    "default_cache_dir",
    "feature_cache_key",
    "ffmpeg_decoder",
    "file_sha256",
    "load_or_analyze",
    "prune_cache",
]
