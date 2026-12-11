"""波形对齐导出的响度测量与增益规划。

测量用 FFmpeg 的 ``ebur128`` 滤镜（ITU-R BS.1770 积分响度 + 真峰值），调整只乘
一个固定增益（``volume``），不用 ``loudnorm`` 的动态模式：它会压缩动态，对无损
原唱音源是破坏性的。

调整对象永远是**写进输出文件的那条音轨**，参考是另一条：

* 对齐字幕视频 + 保留字幕视频音轨 → 调视频音轨，参考原唱音源；
* 对齐字幕视频 + 替换为原唱音源 → 调原唱音源，参考视频音轨；
* 对齐原唱音频（导出 WAV） → 调原唱音源，参考视频音轨。

增益让预计真峰值超过上限时：自动模式把增益压到上限为止；手动模式由用户选择
压到上限，或保留增益并在末端接限幅器。
"""

from __future__ import annotations

import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from krok_helper.errors import ProcessingError
from krok_helper.ffmpeg import _build_subprocess_kwargs, find_tool
from krok_helper.messages import SourceMessage
from krok_helper.types import Logger

LOUDNESS_OFF = "off"
LOUDNESS_AUTO = "auto"
LOUDNESS_MANUAL = "manual"
LOUDNESS_MODES = (LOUDNESS_OFF, LOUDNESS_AUTO, LOUDNESS_MANUAL)

#: 被调整的是哪条音轨：字幕视频自带音轨，或原唱音源。
TRACK_VIDEO = "video"
TRACK_AUDIO = "audio"

#: 预计真峰值上限（dBTP）。AAC 编码会让峰值略涨，留 1 dB 余量。
TRUE_PEAK_CEILING_DB = -1.0
#: 手动增益的可调范围（±dB）。
MANUAL_GAIN_LIMIT_DB = 20.0
#: ebur128 对静音或过短素材给出的积分响度下限，视为测不出。
_SILENCE_LUFS = -70.0
#: 增益绝对值小于此值时当作 0，命令保持原样。
_GAIN_EPSILON_DB = 0.005

_SUMMARY_MARKER = "Summary:"
_INTEGRATED_RE = re.compile(r"^\s*I:\s*(-?(?:\d+(?:\.\d+)?|inf))\s*LUFS", re.MULTILINE)
_PEAK_RE = re.compile(r"^\s*Peak:\s*(-?(?:\d+(?:\.\d+)?|inf))\s*dB", re.MULTILINE)


@dataclass(frozen=True)
class LoudnessStats:
    """一条音轨的测量结果；``None`` 表示测不出（静音、过短或解析失败）。"""

    integrated_lufs: float | None
    true_peak_db: float | None


@dataclass(frozen=True)
class GainPlan:
    """导出与预览实际要用的增益。"""

    mode: str = LOUDNESS_OFF
    adjusted_track: str = TRACK_AUDIO
    #: 实际应用的增益（dB）。
    gain_db: float = 0.0
    #: 未经峰值保护时想要的增益（自动模式即两条音轨的响度差）。
    requested_gain_db: float = 0.0
    #: 增益因峰值上限被压低。
    limited: bool = False
    #: 末端接限幅器（仅手动模式且用户勾选、预计峰值超过上限时）。
    use_limiter: bool = False
    #: 应用增益后的预计真峰值；测不出峰值时为 ``None``。
    predicted_peak_db: float | None = None
    #: 自动模式缺少测量结果，增益按 0 处理。
    unavailable: bool = False

    @property
    def active(self) -> bool:
        return abs(self.gain_db) >= _GAIN_EPSILON_DB or self.use_limiter


NO_GAIN = GainPlan()


def adjusted_track(*, video_target: bool, keep_video_audio: bool) -> str:
    """写进输出文件的是哪条音轨 —— 也就是要调整响度的那条。"""
    return TRACK_VIDEO if video_target and keep_video_audio else TRACK_AUDIO


def reference_track(track: str) -> str:
    return TRACK_AUDIO if track == TRACK_VIDEO else TRACK_VIDEO


def build_loudness_command(ffmpeg_path: str, media_path: Path) -> list[str]:
    return [
        ffmpeg_path,
        "-hide_banner",
        "-nostats",
        "-v",
        "info",
        "-i",
        str(media_path),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-af",
        "ebur128=peak=true:framelog=quiet",
        "-f",
        "null",
        "-",
    ]


def _parse_level(raw: str) -> float | None:
    value = float(raw)
    return value if math.isfinite(value) else None


def parse_loudness_summary(stderr: str) -> LoudnessStats:
    """从 ebur128 的 Summary 段落里取积分响度与真峰值。"""
    marker = stderr.rfind(_SUMMARY_MARKER)
    if marker < 0:
        raise ProcessingError(SourceMessage("响度测量没有输出结果。"))
    summary = stderr[marker:]
    integrated_match = _INTEGRATED_RE.search(summary)
    peak_match = _PEAK_RE.search(summary)
    if integrated_match is None:
        raise ProcessingError(SourceMessage("响度测量没有输出结果。"))
    integrated = _parse_level(integrated_match.group(1))
    if integrated is not None and integrated <= _SILENCE_LUFS:
        integrated = None
    peak = _parse_level(peak_match.group(1)) if peak_match is not None else None
    return LoudnessStats(integrated_lufs=integrated, true_peak_db=peak)


def measure_loudness(
    media_path: Path,
    ffmpeg_dir: Path | None,
    logger: Logger,
    *,
    label: str,
) -> LoudnessStats:
    ffmpeg_path = find_tool("ffmpeg.exe", ffmpeg_dir)
    logger(SourceMessage("正在测量 {label} 响度: {name}", label=label, name=media_path.name))
    result = subprocess.run(
        build_loudness_command(ffmpeg_path, media_path),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=False,
        **_build_subprocess_kwargs(),
    )
    stderr = result.stderr.decode("utf-8", errors="replace")
    if result.returncode != 0:
        raise ProcessingError(SourceMessage(
            "{label} 响度测量失败: {name}\n{stderr}",
            label=label, name=media_path.name, stderr=stderr.strip()[-2000:],
        ))
    stats = parse_loudness_summary(stderr)
    logger(SourceMessage(
        "{label} 响度: {loudness}，真峰值 {peak}",
        label=label,
        loudness=format_lufs(stats.integrated_lufs),
        peak=format_peak(stats.true_peak_db),
    ))
    return stats


def _peak_headroom_gain(requested: float, peak: float | None, ceiling: float) -> float:
    """把正增益压到峰值上限为止；负增益不受影响，原本就超限也不会被强行调低。"""
    if requested <= 0 or peak is None:
        return requested
    return min(requested, max(0.0, ceiling - peak))


def plan_gain(
    mode: str,
    *,
    track: str,
    adjusted: LoudnessStats | None,
    reference: LoudnessStats | None,
    manual_gain_db: float = 0.0,
    allow_limiter: bool = False,
    ceiling_db: float = TRUE_PEAK_CEILING_DB,
) -> GainPlan:
    if mode not in LOUDNESS_MODES or mode == LOUDNESS_OFF:
        return GainPlan(mode=LOUDNESS_OFF, adjusted_track=track)

    peak = adjusted.true_peak_db if adjusted is not None else None
    if mode == LOUDNESS_AUTO:
        if (
            adjusted is None
            or reference is None
            or adjusted.integrated_lufs is None
            or reference.integrated_lufs is None
        ):
            return GainPlan(mode=mode, adjusted_track=track, unavailable=True)
        requested = reference.integrated_lufs - adjusted.integrated_lufs
        gain = _peak_headroom_gain(requested, peak, ceiling_db)
        use_limiter = False
    else:
        requested = max(-MANUAL_GAIN_LIMIT_DB, min(MANUAL_GAIN_LIMIT_DB, float(manual_gain_db)))
        exceeds = peak is not None and requested > 0 and peak + requested > ceiling_db
        if allow_limiter and exceeds:
            gain = requested
            use_limiter = True
        else:
            gain = _peak_headroom_gain(requested, peak, ceiling_db)
            use_limiter = False

    gain = round(gain, 2)
    requested = round(requested, 2)
    predicted = None if peak is None else round(peak + gain, 2)
    return GainPlan(
        mode=mode,
        adjusted_track=track,
        gain_db=gain,
        requested_gain_db=requested,
        limited=gain < requested - _GAIN_EPSILON_DB,
        use_limiter=use_limiter,
        predicted_peak_db=predicted,
    )


def gain_filters(plan: GainPlan, *, ceiling_db: float = TRUE_PEAK_CEILING_DB) -> list[str]:
    """增益对应的 FFmpeg 音频滤镜（按顺序拼进现有滤镜链）；无增益时为空。"""
    filters: list[str] = []
    if abs(plan.gain_db) >= _GAIN_EPSILON_DB:
        filters.append(f"volume={plan.gain_db:.2f}dB:precision=double")
    if plan.use_limiter:
        limit = 10 ** (ceiling_db / 20)
        # level=0：关掉 alimiter 默认的自动电平（它会把整体推到上限）；
        # latency=1：补偿前视缓冲带来的延迟，否则对齐好的音轨会整体晚 attack 毫秒。
        filters.append(f"alimiter=limit={limit:.4f}:attack=5:release=50:level=0:latency=1")
    return filters


def format_lufs(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f} LUFS"


def format_peak(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f} dBTP"


def format_gain(value: float) -> str:
    if abs(value) < 0.05:
        return "0.0 dB"
    return f"{value:+.1f} dB"


def describe_plan(plan: GainPlan) -> SourceMessage | None:
    """导出日志里的一行说明；未调整时返回 ``None``。"""
    if plan.mode == LOUDNESS_OFF:
        return None
    track_label = SourceMessage("字幕视频音轨" if plan.adjusted_track == TRACK_VIDEO else "原唱音源")
    if plan.unavailable:
        return SourceMessage("响度: 缺少测量结果，{track} 不调整", track=track_label)
    if plan.use_limiter:
        return SourceMessage(
            "响度: {track} 增益 {gain}，超出峰值上限的部分由限幅器处理",
            track=track_label, gain=format_gain(plan.gain_db),
        )
    if plan.limited:
        return SourceMessage(
            "响度: {track} 增益 {gain}（受峰值上限限制，目标 {requested}）",
            track=track_label, gain=format_gain(plan.gain_db), requested=format_gain(plan.requested_gain_db),
        )
    return SourceMessage("响度: {track} 增益 {gain}", track=track_label, gain=format_gain(plan.gain_db))
