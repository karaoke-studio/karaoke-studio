from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path


SOURCE_YOUTUBE = "YouTube"
SOURCE_BILIBILI = "Bilibili"
SOURCE_UNKNOWN = "未知"

TASK_STATUS_WAITING = "等待中"
TASK_STATUS_DOWNLOADING = "下载中"
TASK_STATUS_COMPLETED = "已完成"
TASK_STATUS_FAILED = "失败"
TASK_STATUS_CANCELLED = "已取消"

NAMING_RULE_TITLE = "使用标题"
NAMING_RULE_TITLE_UPLOADER = "标题 + 作者"
NAMING_RULE_CUSTOM = "自定义模板"

# 下载超时（秒）的合法取值。settings 的校验和界面下拉框共用这一份，避免各写一份走偏
# ——之前 settings 里硬编码 (5, 10, 15)，下拉框加了新选项后会被静默重置回 5。
TIMEOUT_CHOICES: tuple[int, ...] = (5, 10, 15, 30, 60)
DEFAULT_TIMEOUT = 10


@dataclass(slots=True)
class FormatOption:
    option_id: str
    download_format: str
    format_label: str
    resolution: str
    video_codec: str
    audio_codec: str
    filesize: int | None = None
    ext: str = ""
    note: str = ""
    height: int = 0
    width: int = 0
    is_recommended: bool = False
    requires_merge: bool = False
    filesize_is_estimate: bool = False
    # 需要合并独立音轨时记下视频轨本身，切换音轨（多语言配音）时据此重组格式串和体积。
    video_format_id: str = ""
    video_filesize: int | None = None
    video_filesize_is_estimate: bool = False
    audio_track_id: str = ""


@dataclass(slots=True)
class AudioTrackOption:
    """同一视频的一条音轨（如 YouTube 多语言配音），取该音轨里最合适的纯音频格式。"""

    track_id: str
    format_id: str
    name: str
    language: str = ""
    is_original: bool = False
    is_default: bool = False
    audio_codec: str = ""
    filesize: int | None = None
    filesize_is_estimate: bool = False


@dataclass(slots=True)
class VideoInfo:
    url: str
    source: str
    title: str
    uploader: str
    duration: float | None
    thumbnail_url: str = ""
    thumbnail_bytes: bytes = b""
    webpage_url: str = ""
    width: int = 0
    height: int = 0
    filesize: int | None = None
    formats: list[FormatOption] = field(default_factory=list)
    recommended_option_id: str = ""
    # 只有一条音轨时为空或单元素；第一条是默认（原声）音轨，formats 按它组合。
    audio_tracks: list[AudioTrackOption] = field(default_factory=list)
    subtitles_available: bool = False
    extractor_args_hint: str = ""


@dataclass(slots=True)
class DownloadTask:
    task_id: str
    url: str
    title: str
    source: str
    selected_format: FormatOption | None = None
    output_path: Path | None = None
    status: str = TASK_STATUS_WAITING
    progress: float = 0.0
    speed_text: str = ""
    filesize: int | None = None
    downloaded_bytes: int = 0
    error_message: str = ""
    local_file: Path | None = None
    # 不勾选「自动合并音视频」且所选格式需要合并时，音轨单独落盘的文件。
    audio_file: Path | None = None
    cancel_requested: bool = False
    info: VideoInfo | None = None
    available_formats: list[FormatOption] = field(default_factory=list)
    selected_audio_track_id: str = ""
    progress_total_phases: int = 1
    progress_phase_index: int = 0
    progress_phase_bytes: int = 0
    progress_phase_name: str = ""
    progress_phase_source_name: str = ""
    progress_phase_totals: list[int] = field(default_factory=list)
    progress_phase_downloaded: list[int] = field(default_factory=list)
    progress_merge_active: bool = False
    speed_samples: deque[tuple[float, int]] = field(default_factory=lambda: deque(maxlen=120))
    naming_rule: str = NAMING_RULE_TITLE
    custom_template: str = "{title}"
    merge_video_audio: bool = True
    download_thumbnail: bool = False
    settings_confirmed: bool = False


@dataclass(slots=True)
class DownloadOptions:
    save_dir: str
    naming_rule: str = NAMING_RULE_TITLE
    custom_template: str = "{title}"
    merge_video_audio: bool = True
    download_thumbnail: bool = False
    download_subtitle: bool = False
    concurrent_count: int = 3
    timeout: int = 10
    retry_count: int = 3
    cookie_file: str = ""
    # B 站走多连接下载（aria2c，找不到时自动退回 HTTP 分块），见 ytdlp_service 顶部注释
    use_aria2c: bool = True
