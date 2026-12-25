"""Project-session state independent from the Qt subtitle frontend."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from krok_helper.messages import SourceMessage
from krok_helper.models import MediaInfo
from krok_helper.subtitle_render.domain.audio_visualizer import (
    AudioVisualizerConfig,
    audio_visualizer_to_dict,
)
from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.roll import (
    RollSegmentConfig,
    roll_segment_to_dict,
)
from krok_helper.subtitle_render.contracts import SubtitleProjectState
from krok_helper.subtitle_render.serialization.compat import merge_extensible_value
from krok_helper.subtitle_render.domain.timing import (
    GuideSymbol,
    TimingTrack,
    guide_symbol_has_visual,
)
from krok_helper.subtitle_render.domain.models import (
    Style,
    TRACK_TIMING_FIELDS,
    style_to_dict,
)
from krok_helper.subtitle_render.project.store import (
    background_payload,
    project_payload,
    split_project_paths,
)
from krok_helper.subtitle_render.serialization.timing import (
    guide_symbol_to_dict,
    line_animation_override_to_dict,
    line_post_filter_override_to_dict,
    subtitle_loading_settings_to_dict,
    track_page_plan_to_dict,
)
from krok_helper.subtitle_render.sources.line_groups import source_line_group_to_dict
from krok_helper.subtitle_render.sources.lower_ruby import LowerRubySource
from krok_helper.subtitle_render.sources.sug import (
    SugSnapshot,
    match_legacy_sug_output,
    saved_sug_source_id,
)


def _sync_scanline_image_search_roots(project_path: Optional[Path]) -> None:
    """把工程所在目录登记为自定义图片扫字线的渲染期回退搜索根。

    .yurika 移动/换机后素材绝对路径失效时按该目录 basename 兜底查找
    （2026-10 用户口径）；无工程身份时清空搜索根。
    """

    from krok_helper.subtitle_render.engine.fx.scanline_image_asset import (
        set_scanline_image_search_roots,
    )

    if project_path is None:
        set_scanline_image_search_roots([])
        return
    set_scanline_image_search_roots([Path(project_path).parent])


_PROJECT_OWNED_KEYS = frozenset(
    {
        "schema_version",
        "subtitle_path",
        "lower_ruby_sug_path",
        "subtitle_sug_axis_singer_ids",
        "subtitle_sug_axis_name",
        "subtitle_sug_source_id",
        "source_line_group",
        "display_timing",
        "video_path",
        "audio_path",
        "style",
        "screen",
        "selected_scheme_key",
        "output",
        "background",
        "line_layout_indices",
        "line_breaks_before",
        "char_role_labels",
        "char_role_texts",
        "line_guide_symbols",
        "line_inline_guide_symbols",
        "guide_symbol_table",
        "line_display_overrides",
        "line_animation_overrides",
        "line_post_filter_overrides",
        "line_wipe_reverse_overrides",
        "line_volume_host_overrides",
        "line_volume_duration_overrides",
        "line_lit_host_overrides",
        "page_plan",
        "loading_settings_mode",
        "loading_settings",
        "loading_settings_snapshot",
        "extra_subtitle_sources",
        "project_role_names",
        "pre_roll",
        "post_roll",
        "audio_visualizer",
    }
)
_PROJECT_EXTENSIBLE_FIELDS = frozenset(
    {
        "style",
        "screen",
        "output",
        "background",
        "page_plan",
        "loading_settings",
        "loading_settings_snapshot",
        "line_guide_symbols",
        "line_inline_guide_symbols",
        "line_animation_overrides",
        "line_post_filter_overrides",
        "extra_subtitle_sources",
        "pre_roll",
        "post_roll",
        "audio_visualizer",
    }
)


@dataclass
class ExtraSubtitleSource:
    """One secondary lyrics source, such as an N3 chorus track."""

    name: str
    path: Path
    track: TimingTrack
    sug_axis_singer_ids: Optional[frozenset[str]] = None
    """SUG 分色分轴：该副源对应的分组歌手集合；``None`` = 普通整份源。"""

    source_baseline: Optional[TimingTrack] = None
    """该源上一次接受的解析基线（供分轴重载合并本地编辑；不持久化）。"""
    snapshot: bool = False
    """内存交接的轴不监视磁盘文件。"""


@dataclass(frozen=True)
class SubtitleTrackMutation:
    """One document-owned track mutation with stable undo snapshots."""

    track_index: int
    before: TimingTrack
    after: TimingTrack
    result: Any = None

    @property
    def changed(self) -> bool:
        return self.before != self.after


@dataclass(frozen=True)
class SubtitleTracksMutation:
    """One atomic mutation spanning multiple document-owned tracks."""

    track_indices: tuple[int, ...]
    before: tuple[TimingTrack, ...]
    after: tuple[TimingTrack, ...]
    result: Any = None

    @property
    def changed(self) -> bool:
        return self.before != self.after


@dataclass
class SubtitleProjectDocument:
    """Mutable project content shared by UI, preview, and export adapters."""

    timing_track: Optional[TimingTrack] = None
    extra_sources: list[ExtraSubtitleSource] = field(default_factory=list)
    subtitle_path: Optional[Path] = None
    subtitle_axis_singer_ids: Optional[frozenset[str]] = None
    """主字幕槽位的 SUG 轴过滤（主分组的歌手集合）；``None`` = 未分轴。"""
    subtitle_axis_name: Optional[str] = None
    """主字幕槽位对应的 SUG 主分组名（仅展示用）；``None`` = 未分轴或未知。"""
    video_path: Optional[Path] = None
    video_info: Optional[MediaInfo] = None
    background_source: Optional[BackgroundSource] = None
    audio_path: Optional[Path] = None
    audio_info: Optional[MediaInfo] = None
    style: Style = field(default_factory=Style)
    role_names: list[str] = field(default_factory=list)
    pre_roll: Optional[RollSegmentConfig] = None
    """前黑段配置（片头插入）；``None`` = 从未配置（写盘时省键）。"""
    post_roll: Optional[RollSegmentConfig] = None
    """后黑段配置（片尾追加）；``None`` = 从未配置（写盘时省键）。"""
    audio_visualizer: Optional[AudioVisualizerConfig] = None
    """音频可视化图层；``None`` = 从未配置（写盘时省键）。"""
    lower_ruby_source: LowerRubySource | None = None
    preserved_project_data: dict[str, Any] = field(default_factory=dict, repr=False)

    def sync_lower_rubies(self) -> int:
        """Refresh derived readings after a source edit or track snapshot restore."""
        source = self.lower_ruby_source
        if source is None:
            for track in self.tracks():
                for line in track.lines:
                    line.lower_rubies = None
            return 0
        targets = [self.timing_track] if self.timing_track is not None else []
        for extra in self.extra_sources:
            same_file = extra.path == self.subtitle_path or (extra.snapshot and self.subtitle_path is None)
            if same_file and extra.sug_axis_singer_ids is not None:
                targets.append(extra.track)
            else:
                for line in extra.track.lines:
                    line.lower_rubies = ()
        return source.match(targets)

    def tracks(self) -> list[TimingTrack]:
        """Return primary and secondary timing tracks in their UI source order."""
        tracks = [] if self.timing_track is None else [self.timing_track]
        tracks.extend(source.track for source in self.extra_sources)
        return tracks

    def track_at(self, index: int) -> Optional[TimingTrack]:
        """Return one timing track by UI source index (primary is index zero)."""
        if index == 0:
            return self.timing_track
        if 1 <= index <= len(self.extra_sources):
            return self.extra_sources[index - 1].track
        return None

    def replace_track(self, index: int, track: TimingTrack) -> bool:
        """Replace one timing track while preserving its source identity."""
        if index == 0:
            self.timing_track = track
            return True
        if 1 <= index <= len(self.extra_sources):
            self.extra_sources[index - 1].track = track
            return True
        return False

    def mutate_track(
        self,
        index: int,
        operation: Callable[[TimingTrack], Any],
    ) -> Optional[SubtitleTrackMutation]:
        """Run one in-place track operation and capture undo-safe snapshots."""
        track = self.track_at(index)
        if track is None:
            return None
        before = deepcopy(track)
        result = operation(track)
        return SubtitleTrackMutation(
            track_index=int(index),
            before=before,
            after=deepcopy(track),
            result=result,
        )

    def mutate_tracks(
        self,
        indices: tuple[int, ...],
        operation: Callable[[tuple[TimingTrack, ...]], Any],
    ) -> Optional[SubtitleTracksMutation]:
        """Run one atomic multi-track operation with stable undo snapshots."""
        tracks: list[TimingTrack] = []
        for index in indices:
            track = self.track_at(index)
            if track is None:
                return None
            tracks.append(track)
        selected = tuple(tracks)
        before = tuple(deepcopy(track) for track in selected)
        result = operation(selected)
        return SubtitleTracksMutation(
            track_indices=tuple(int(index) for index in indices),
            before=before,
            after=tuple(deepcopy(track) for track in selected),
            result=result,
        )

    def clear_loaded_media(self) -> None:
        """Clear source material while preserving current project style."""
        self.timing_track = None
        self.extra_sources = []
        self.lower_ruby_source = None
        self.subtitle_path = None
        self.subtitle_axis_singer_ids = None
        self.subtitle_axis_name = None
        self.video_path = None
        self.video_info = None
        self.background_source = None
        self.audio_path = None
        self.audio_info = None
        self.role_names = []
        self.preserved_project_data = {}

    def remember_project_data(self, data: dict) -> None:
        """Keep forward-compatible fields that this version does not own."""

        self.preserved_project_data = deepcopy(data) if isinstance(data, dict) else {}

    def remember_project_data_snapshot(self, snapshot: dict) -> None:
        """Adopt an already-isolated snapshot (deepcopy done on a worker thread)."""

        self.preserved_project_data = snapshot if isinstance(snapshot, dict) else {}

    def to_project_data(
        self,
        *,
        screen: dict,
        selected_scheme_key: str,
        output: dict,
    ) -> dict:
        """Serialize project-owned content with UI settings supplied as plain data."""
        independent_audio = (
            self.audio_path
            if self.audio_path is not None and self.audio_path != self.video_path
            else None
        )
        track_data = _track_project_data(self.timing_track)
        extra_subtitle_sources = [
            {
                "name": source.name,
                "path": str(source.path),
                **(
                    {
                        "sug_axis_singer_ids": sorted(source.sug_axis_singer_ids)
                    }
                    if source.sug_axis_singer_ids is not None
                    else {}
                ),
                **({"sug_source_id": list(source.track.sug_source_id)}
                   if source.track.sug_source_id else {}),
                **_track_project_data(source.track),
            }
            for source in self.extra_sources
        ] or None
        background = self.background_source
        payload = project_payload(
            subtitle_path=self.subtitle_path,
            subtitle_sug_axis_singer_ids=(
                sorted(self.subtitle_axis_singer_ids)
                if self.subtitle_axis_singer_ids is not None
                else None
            ),
            subtitle_sug_axis_name=self.subtitle_axis_name,
            video_path=self.video_path,
            audio_path=independent_audio,
            background=(
                background_payload(
                    kind=background.kind,
                    path=Path(background.path) if background.path else None,
                    color=background.color,
                    source_fps=background.source_fps,
                    sequence_start_number=background.sequence_start_number,
                    video_offset_ms=background.video_offset_ms,
                    image_fit=background.image_fit,
                    motion=background.motion,
                )
                if background is not None
                else None
            ),
            style=style_to_dict(self.style),
            screen=dict(screen),
            selected_scheme_key=selected_scheme_key,
            extra_subtitle_sources=extra_subtitle_sources,
            project_role_names=list(self.role_names),
            pre_roll=(
                roll_segment_to_dict(self.pre_roll) if self.pre_roll is not None else None
            ),
            post_roll=(
                roll_segment_to_dict(self.post_roll)
                if self.post_roll is not None
                else None
            ),
            audio_visualizer=(
                audio_visualizer_to_dict(self.audio_visualizer)
                if self.audio_visualizer is not None
                else None
            ),
            output=dict(output),
            **track_data,
        )
        if self.lower_ruby_source is not None:
            payload["lower_ruby_sug_path"] = str(self.lower_ruby_source.path)
        if self.timing_track and self.timing_track.sug_source_id:
            payload["subtitle_sug_source_id"] = list(self.timing_track.sug_source_id)
        return _merge_preserved_project_data(self.preserved_project_data, payload)


def reconcile_sug_sources(data: dict) -> tuple[dict[Path, SugSnapshot], list[str]]:
    """Rebind saved track settings before applying them, even if the primary moved."""
    extras = data.get("extra_subtitle_sources")
    extras = extras if isinstance(extras, list) else []
    by_path: dict[Path, list[int]] = {}
    for index, item in enumerate([data, *extras], -1):
        if not isinstance(item, dict):
            continue
        raw_path = item.get("subtitle_path" if index == -1 else "path")
        if isinstance(raw_path, str) and Path(raw_path).suffix.lower() == ".sug":
            by_path.setdefault(Path(raw_path), []).append(index)

    snapshots = {}
    removed = []
    keys = set(_track_project_data(None)) | {"display_timing", "guide_symbol_table", "source_line_group"}
    # Keep unrelated files in place, including interleaved sources from other projects.
    replacements = {}
    for path, indices in by_path.items():
        if not path.is_file():
            continue
        snapshot = SugSnapshot.read(path)
        snapshots[path] = snapshot
        specs = snapshot.outputs
        owns_primary = -1 in indices
        records = {}
        for index in indices:
            if index == -1:
                records[index] = {
                    **{k: data[k] for k in keys if k in data},
                    "name": data.get("subtitle_sug_axis_name"),
                    "sug_source_id": data.get("subtitle_sug_source_id"),
                    "sug_axis_singer_ids": data.get("subtitle_sug_axis_singer_ids"),
                }
            else:
                records[index] = extras[index]
        # A legacy single-track .yurika intentionally saved a filter snapshot.
        # Only expand it when the linked file now contains multiple editing tracks.
        if len(snapshot.project.tracks) == 1 and all(
            item.get("sug_source_id") is None for item in records.values()
        ):
            continue
        saved = {}
        # Reserve persistent identities before trying any legacy name or singer match.
        for index, item in sorted(records.items(), key=lambda pair: pair[1].get("sug_source_id") is None):
            raw_id = item.get("sug_source_id")
            if raw_id is not None:
                source_id = saved_sug_source_id(raw_id)
                if source_id in saved:
                    raise ValueError(SourceMessage("SUG 工程、歌词轴或分组的 ID 缺失或重复。"))
            else:
                raw_filter = item.get("sug_axis_singer_ids")
                if index != -1 and owns_primary and raw_filter is None:
                    # A separate whole-file copy was explicitly added to an older project.
                    continue
                position = match_legacy_sug_output(
                    list(specs.values()), item.get("name"),
                    frozenset(raw_filter) if isinstance(raw_filter, list) else None,
                )
                source_id = list(specs)[position] if position is not None else None
                if source_id is None or source_id in saved:
                    if any(item.get(k) is not None for k in keys):
                        removed.append(str(item.get("name") or path.stem))
                    continue
            saved[source_id] = item
            if source_id not in specs:
                removed.append(str(item.get("name") or path.stem))

        if owns_primary:
            for key in keys:
                data.pop(key, None)
        new_extras = []
        for source_id, spec in specs.items():
            split = len(specs) > 1 or source_id[2] is not None
            item = saved.get(source_id, {})
            if owns_primary and spec.is_primary:
                data.update({k: item[k] for k in keys if k in item})
                data["subtitle_sug_source_id"] = list(source_id)
                data["subtitle_sug_axis_name"] = spec.name if split else None
                data["subtitle_sug_axis_singer_ids"] = sorted(spec.singer_ids) if split else None
            else:
                new_extras.append(dict(
                    item, name=spec.name if split else path.stem, path=str(path),
                    sug_source_id=list(source_id),
                    sug_axis_singer_ids=sorted(spec.singer_ids) if split else None,
                ))
        slots = [
            i for i in indices if i >= 0 and (
                not owns_primary or extras[i].get("sug_source_id") is not None
                or extras[i].get("sug_axis_singer_ids") is not None
            )
        ]
        for i in slots:
            replacements[i] = []
        replacements[slots[0] if slots else len(extras)] = new_extras
    if replacements:
        data["extra_subtitle_sources"] = [
            source for i, item in enumerate(extras) for source in replacements.get(i, [item])
        ] + replacements.get(len(extras), [])
    return snapshots, removed


def _merge_preserved_project_data(source: dict, current: dict) -> dict:
    """Overlay current owned values while retaining unknown future fields."""

    merged = {
        key: deepcopy(value)
        for key, value in source.items()
        if key not in _PROJECT_OWNED_KEYS
    }
    for key in _PROJECT_EXTENSIBLE_FIELDS:
        current_value = current.get(key)
        source_value = source.get(key)
        if not isinstance(current_value, (dict, list)) or not isinstance(
            source_value, type(current_value)
        ):
            continue
        current[key] = merge_extensible_value(
            source_value,
            current_value,
            path=(key,),
        )
    merged.update(current)
    return merged


def _track_display_timing_dict(track: Optional[TimingTrack]) -> Optional[dict]:
    """序列化按轴时间策略；全默认（跟随、无覆盖）返回 ``None`` 不写键。"""

    timing = getattr(track, "display_timing", None) if track is not None else None
    if timing is None:
        return None
    overrides = {
        str(field): value
        for field, value in (timing.overrides or {}).items()
        if field in TRACK_TIMING_FIELDS
    }
    if timing.follow_main and not overrides:
        return None
    return {"follow_main": bool(timing.follow_main), "overrides": overrides}


def _track_project_data(track: Optional[TimingTrack]) -> dict:
    """Return the stable ``.yurika`` projection of one timing track."""
    if track is None:
        return {
            "line_layout_indices": None,
            "line_breaks_before": None,
            "char_role_labels": None,
            "char_role_texts": None,
            "line_guide_symbols": None,
            "line_inline_guide_symbols": None,
            "line_display_overrides": None,
            "line_animation_overrides": None,
            "line_post_filter_overrides": None,
            "line_wipe_reverse_overrides": None,
            "line_volume_host_overrides": None,
            "line_volume_duration_overrides": None,
            "line_lit_host_overrides": None,
            "page_plan": None,
            "loading_settings_mode": None,
            "loading_settings": None,
            "loading_settings_snapshot": None,
        }
    glyph_table, table_payload = _guide_symbol_dedup_table(track)
    role_rows = _char_role_rows(track)
    data = {
        "line_layout_indices": [
            int(getattr(line, "layout_index", 0) or 0) for line in track.lines
        ],
        "line_breaks_before": [
            str(getattr(line, "break_before", "none")) for line in track.lines
        ],
        "char_role_labels": role_rows,
        # Lyric cells of every row, so a reopened project can find the lines
        # these roles belong to after the source file gained or lost lines.
        "char_role_texts": (
            [[char.text for char in line.chars] for line in track.lines]
            if role_rows is not None
            else None
        ),
        "line_guide_symbols": _guide_symbol_rows(track, glyph_table),
        "line_inline_guide_symbols": _inline_guide_symbol_rows(track, glyph_table),
        "line_display_overrides": _display_override_rows(track),
        "line_animation_overrides": _animation_override_rows(track),
        "line_post_filter_overrides": _post_filter_override_rows(track),
        "line_wipe_reverse_overrides": _wipe_reverse_override_rows(track),
        "line_volume_host_overrides": _head_override_rows(track, "volume_head_override"),
        "line_volume_duration_overrides": _volume_duration_override_rows(track),
        "line_lit_host_overrides": _head_override_rows(track, "lit_head_override"),
        "page_plan": track_page_plan_to_dict(track.page_plan),
        "loading_settings_mode": track.loading_settings_mode,
        "loading_settings": (
            subtitle_loading_settings_to_dict(track.loading_settings)
            if track.loading_settings is not None
            else None
        ),
        "loading_settings_snapshot": subtitle_loading_settings_to_dict(
            track.loading_settings_snapshot
        ),
    }
    display_timing_data = _track_display_timing_dict(track)
    if track.source_line_group is not None:
        data["source_line_group"] = source_line_group_to_dict(track.source_line_group)
    if display_timing_data is not None:
        data["display_timing"] = display_timing_data
    if table_payload:
        data["guide_symbol_table"] = table_payload
    return data


def _char_role_rows(track: TimingTrack) -> Optional[list]:
    rows = [
        [char.role_label for char in line.chars]
        if any(char.role_label for char in line.chars)
        else None
        for line in track.lines
    ]
    return rows if any(row is not None for row in rows) else None


def _guide_symbol_dedup_table(
    track: TimingTrack,
) -> tuple[dict[GuideSymbol, str], dict[str, dict]]:
    """收集被 ≥2 个槽位引用的导唱符；它们只序列化一次，行数据存 ID。

    精细 SVG 的完整轮廓可达上万条命令，而典型用法是同一符号应用到几十上百
    行——按行内嵌会让 ``.yurika`` 与保存/加载一起膨胀。仅被引用一次的符号
    保持内嵌，旧版本（以及旧程序）读到的仍是完整行数据。
    """
    counts: dict[GuideSymbol, int] = {}
    for line in track.lines:
        if line.guide_symbol is not None:
            counts[line.guide_symbol] = counts.get(line.guide_symbol, 0) + 1
        for index, symbol in line.inline_guide_symbols.items():
            if 0 <= index < len(line.chars) and guide_symbol_has_visual(symbol):
                counts[symbol] = counts.get(symbol, 0) + 1
    table: dict[GuideSymbol, str] = {}
    payload: dict[str, dict] = {}
    for symbol, count in counts.items():
        if count >= 2:
            glyph_id = f"g{len(payload)}"
            table[symbol] = glyph_id
            payload[glyph_id] = guide_symbol_to_dict(symbol)
    return table, payload


def _guide_symbol_row(
    symbol: Optional[GuideSymbol], table: dict[GuideSymbol, str]
) -> object:
    glyph_id = table.get(symbol) if symbol is not None else None
    if glyph_id is not None:
        return glyph_id
    return guide_symbol_to_dict(symbol)


def _guide_symbol_rows(
    track: TimingTrack, table: dict[GuideSymbol, str]
) -> Optional[list]:
    rows = [_guide_symbol_row(line.guide_symbol, table) for line in track.lines]
    return rows if any(row is not None for row in rows) else None


def _inline_guide_symbol_rows(
    track: TimingTrack, table: dict[GuideSymbol, str]
) -> Optional[list]:
    rows = [
        {
            str(index): _guide_symbol_row(symbol, table)
            for index, symbol in sorted(line.inline_guide_symbols.items())
            if 0 <= index < len(line.chars) and guide_symbol_has_visual(symbol)
        }
        or None
        for line in track.lines
    ]
    return rows if any(row is not None for row in rows) else None


def _display_override_rows(track: TimingTrack) -> Optional[list]:
    rows = [
        [line.display_start_override_ms, line.display_end_override_ms]
        if line.display_start_override_ms is not None
        or line.display_end_override_ms is not None
        else None
        for line in track.lines
    ]
    return rows if any(row is not None for row in rows) else None


def _animation_override_rows(track: TimingTrack) -> Optional[list]:
    rows = [
        line_animation_override_to_dict(line.animation_override) for line in track.lines
    ]
    return rows if any(row is not None for row in rows) else None


def _wipe_reverse_override_rows(track: TimingTrack) -> Optional[list]:
    rows = [line.wipe_reverse_override for line in track.lines]
    return rows if any(row is not None for row in rows) else None


def _post_filter_override_rows(track: TimingTrack) -> Optional[list]:
    """与主、副字幕的行下标对齐；全轨继承时省略字段，旧工程保持原格式。"""
    rows = [line_post_filter_override_to_dict(line.post_filter_override) for line in track.lines]
    return rows if any(row is not None for row in rows) else None


def _head_override_rows(track: TimingTrack, field_name: str) -> Optional[list]:
    """挂载行开关（音量柱/指示灯特效）的逐行覆盖；全部 None 时不落键。"""
    rows = [getattr(line, field_name, None) for line in track.lines]
    return rows if any(row is not None for row in rows) else None


def _volume_duration_override_rows(track: TimingTrack) -> Optional[list]:
    """音量柱逐行倒数时长覆盖；全部 None 时不落键。"""
    rows = [
        max(int(line.volume_duration_override_ms), 0)
        if getattr(line, "volume_duration_override_ms", None) is not None
        else None
        for line in track.lines
    ]
    return rows if any(row is not None for row in rows) else None


@dataclass
class SubtitleProjectSession:
    """Single owner for mutable project lifecycle and recovery identity."""

    path: Optional[Path] = None
    dirty: bool = False
    saving: bool = False
    save_error: Optional[str] = None
    generation: int = 0
    revision: int = 0
    saved_revision: int = 0
    disk_revision: Any = None
    missing_resources: tuple[tuple[str, Path], ...] = ()
    unresolved_resource_labels: set[str] = field(default_factory=set)
    missing_resource_source_data: Optional[dict] = None
    suppress_guide_role_prompt: bool = False

    def set_dirty(self, dirty: bool) -> bool:
        """Set dirty state and return its previous value."""
        was_dirty = self.dirty
        self.dirty = bool(dirty)
        if dirty and not was_dirty:
            self.revision += 1
        if dirty or not self.saving:
            self.save_error = None
        return was_dirty

    def mark_dirty(self) -> tuple[bool, bool]:
        """Record a mutation and return ``(was_dirty, had_save_error)``."""
        was_dirty = self.dirty
        had_save_error = self.save_error is not None
        self.revision += 1
        self.dirty = True
        self.save_error = None
        return was_dirty, had_save_error

    def record_save_inspection_failure(self, error: str) -> None:
        """Publish a pre-save disk inspection failure without starting a save."""
        self.saving = False
        self.save_error = str(error)

    def begin_save(self) -> int:
        """Enter saving state and return the content revision being persisted."""
        revision_at_save = int(self.revision)
        self.saving = True
        self.save_error = None
        return revision_at_save

    def fail_save(self, error: str) -> None:
        """Leave saving state while retaining dirty content and its failure."""
        self.saving = False
        self.save_error = str(error)

    def complete_save(
        self,
        *,
        path: Path,
        disk_revision: Any,
        saved_revision: int,
    ) -> None:
        """Adopt the successful on-disk identity without hiding dirty side effects."""
        self.path = Path(path)
        self.disk_revision = disk_revision
        self.saved_revision = int(saved_revision)
        self.saving = False
        self.save_error = None
        _sync_scanline_image_search_roots(self.path)

    def begin_generation(self) -> None:
        """Invalidate state tied to the previously loaded project."""
        self.generation += 1
        self.suppress_guide_role_prompt = False
        self.revision = 0
        self.saved_revision = 0
        self.disk_revision = None
        self.missing_resources = ()
        self.unresolved_resource_labels = set()
        self.missing_resource_source_data = None

    def adopt_project_identity(
        self,
        *,
        path: Optional[Path],
        disk_revision: Any,
        missing_resources: tuple[tuple[str, Path], ...]
        | list[tuple[str, Path]] = (),
        source_data: Optional[dict] = None,
        source_snapshot: Optional[dict] = None,
    ) -> None:
        """Adopt one loaded/imported/recovered project identity atomically."""
        self.path = Path(path) if path is not None else None
        self.disk_revision = disk_revision
        self.remember_missing_resources(
            missing_resources,
            source_data if isinstance(source_data, dict) else {},
            snapshot=source_snapshot,
        )
        _sync_scanline_image_search_roots(self.path)

    def remember_missing_resources(
        self,
        missing: tuple[tuple[str, Path], ...] | list[tuple[str, Path]],
        source_data: dict,
        *,
        snapshot: Optional[dict] = None,
    ) -> None:
        """Record unavailable paths without adopting them into loaded document state.

        ``snapshot`` optionally supplies an already-isolated copy of
        ``source_data`` (the load path deep-copies on a worker thread), so the
        GUI thread never deep-copies a multi-megabyte project payload again.
        """
        self.missing_resources = tuple(missing)
        self.unresolved_resource_labels = {label for label, _path in missing}
        self.missing_resource_source_data = (
            (snapshot if isinstance(snapshot, dict) else deepcopy(source_data))
            if self.missing_resources
            else None
        )

    def resolve_missing_resource_labels(self, labels: set[str]) -> bool:
        """Forget unavailable references explicitly replaced by the user."""
        if not labels:
            return False
        before = set(self.unresolved_resource_labels)
        self.unresolved_resource_labels = before - set(labels)
        if self.missing_resources:
            self.missing_resources = tuple(
                item for item in self.missing_resources if item[0] not in labels
            )
        if not self.unresolved_resource_labels:
            self.missing_resource_source_data = None
        return before != self.unresolved_resource_labels

    def merge_unresolved_resource_references(self, payload: dict) -> dict:
        """Keep skipped missing paths in project data until explicitly replaced."""
        source = self.missing_resource_source_data
        labels = self.unresolved_resource_labels
        if not isinstance(source, dict) or not labels:
            return payload
        merged = deepcopy(payload)
        source_paths = split_project_paths(source)
        if "主字幕" in labels and not merged.get("subtitle_path"):
            path = source_paths["subtitle_path"]
            merged["subtitle_path"] = str(path) if path is not None else None
        background_labels = {"背景视频", "背景图片", "背景图片序列"}
        if labels & background_labels and not merged.get("background"):
            source_background = source.get("background")
            if isinstance(source_background, dict):
                merged["background"] = deepcopy(source_background)
            elif source_paths["video_path"] is not None:
                merged["video_path"] = str(source_paths["video_path"])
        if "独立音频" in labels and not merged.get("audio_path"):
            path = source_paths["audio_path"]
            merged["audio_path"] = str(path) if path is not None else None
        source_extras = source.get("extra_subtitle_sources")
        if isinstance(source_extras, list):
            current_extras = (
                list(merged.get("extra_subtitle_sources"))
                if isinstance(merged.get("extra_subtitle_sources"), list)
                else []
            )
            current_paths = {
                str(item.get("path") or "")
                for item in current_extras
                if isinstance(item, dict)
            }
            for index, item in enumerate(source_extras, start=1):
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip() or str(index)
                label = f"副字幕「{name}」"
                path_text = str(item.get("path") or "").strip()
                if label in labels and path_text and path_text not in current_paths:
                    current_extras.append(deepcopy(item))
                    current_paths.add(path_text)
            if current_extras:
                merged["extra_subtitle_sources"] = current_extras
        return merged

    def snapshot(
        self,
        *,
        has_project: bool,
        exporting: bool,
        recovery_path: Optional[Path],
    ) -> SubtitleProjectState:
        """Build the immutable state published to the host shell."""
        path = self.path
        return SubtitleProjectState(
            display_name=path.name if path is not None else "未命名项目",
            path=path,
            has_project=bool(has_project),
            dirty=bool(self.dirty),
            saving=bool(self.saving),
            save_error=self.save_error,
            exporting=bool(exporting),
            recovery_path=recovery_path,
            missing_resources=self.missing_resources,
        )
