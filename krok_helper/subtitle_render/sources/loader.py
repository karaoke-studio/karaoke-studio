"""Subtitle-source loading contract independent from the Qt frontend."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional

from krok_helper.subtitle_render.sources.kra import load_kra_timing_track
from krok_helper.subtitle_render.sources.subtitles import load_nicokara_lrc
from krok_helper.subtitle_render.sources.sug import (
    SugAxisTrack,
    SugSnapshot,
    load_sug_axis_tracks,
    sug_axis_tracks_from_project,
    load_sug_timing_track,
    timing_track_from_sug_project,
)
from krok_helper.subtitle_render.domain.timing import TimingTrack


@dataclass(frozen=True)
class SugReloadTracks:
    """SUG 自身的输出，以及工程按歌手筛选或单独引用的整份字幕。"""

    axes: list[SugAxisTrack]
    by_filter: dict[frozenset[str] | None, TimingTrack]


class SubtitleSourceLoader:
    """Route disk and in-memory subtitle sources through one explicit boundary."""

    @staticmethod
    def load_file(
        path: Path,
        *,
        software_compensation_ms: int = 0,
        singer_filter: Collection[str] | None = None,
        keep_singer_label_text: bool = False,
        sug_singer_guide_each_line: bool = False,
    ) -> TimingTrack:
        """Load SUG/KRA explicitly, retaining the legacy Nicokara LRC fallback."""
        path = Path(path)
        if path.suffix.lower() == ".sug":
            return load_sug_timing_track(
                path,
                software_compensation_ms=int(software_compensation_ms),
                singer_filter=singer_filter,
                singer_guide_each_line=sug_singer_guide_each_line,
            )
        if path.suffix.lower() == ".kra":
            return load_kra_timing_track(path, keep_singer_label_text=keep_singer_label_text)
        return load_nicokara_lrc(path, keep_singer_label_text=keep_singer_label_text)

    @staticmethod
    def load_sug(
        path: Path,
        *,
        software_compensation_ms: int = 0,
        singer_filter: Collection[str] | None = None,
        source_id: tuple[str, str, str | None] | None = None,
        snapshot: SugSnapshot | None = None,
        singer_guide_each_line: bool = False,
    ) -> TimingTrack:
        return load_sug_timing_track(
            Path(path),
            source_id=source_id,
            snapshot=snapshot,
            singer_guide_each_line=singer_guide_each_line,
            software_compensation_ms=int(software_compensation_ms),
            singer_filter=singer_filter,
        )

    @staticmethod
    def load_sug_axes(
        path: Path,
        *,
        software_compensation_ms: int = 0,
        singer_guide_each_line: bool = False,
    ) -> list[SugAxisTrack]:
        """Parse a ``.sug`` into one track per axis group (single axis if none)."""
        return load_sug_axis_tracks(
            Path(path),
            software_compensation_ms=int(software_compensation_ms),
            singer_guide_each_line=singer_guide_each_line,
        )

    def load_sug_reload_tracks(
        self,
        path: Path,
        *,
        software_compensation_ms: int,
        singer_guide_each_line: bool,
        guide_overrides: Mapping[tuple[str, str, str | None], bool],
        guides_by_filter: Mapping[frozenset[str] | None, bool],
    ) -> SugReloadTracks:
        """同一份 SUG 只读一次。各轴按输出 ID 取导唱符设置，旧工程按歌手筛选条件取。"""
        if not guides_by_filter and not guide_overrides:
            axes = self.load_sug_axes(
                path,
                software_compensation_ms=software_compensation_ms,
                singer_guide_each_line=singer_guide_each_line,
            )
            return SugReloadTracks(axes, {})

        snapshot = SugSnapshot.read(path)
        axes = snapshot.axes(
            software_compensation_ms=software_compensation_ms,
            base_dir=path.parent,
            singer_guide_each_line=singer_guide_each_line,
            guide_overrides=guide_overrides,
        )
        by_filter = {}
        primary_guide = guide_overrides.get(axes[0].track.sug_source_id, singer_guide_each_line)
        for ids, each_line in guides_by_filter.items():
            if ids is None and not axes[0].is_split and each_line == primary_guide:
                # 整份引用与主轴内容相同，但不绑定 SUG 输出 ID。
                by_filter[None] = replace(axes[0].track, sug_source_id=None)
            elif ids is None or not axes[0].is_split:
                by_filter[ids] = self.load_sug(
                    path,
                    software_compensation_ms=software_compensation_ms,
                    singer_filter=ids,
                    singer_guide_each_line=each_line,
                    snapshot=snapshot,
                )
        return SugReloadTracks(axes, by_filter)

    @staticmethod
    def load_sug_project(
        project: object,
        *,
        nicokara_tags: Optional[dict] = None,
        software_compensation_ms: int = 0,
        base_dir: Optional[Path] = None,
        expand_axes: bool = False,
        singer_guide_each_line: bool = False,
    ) -> TimingTrack | list[SugAxisTrack]:
        convert = sug_axis_tracks_from_project if expand_axes else timing_track_from_sug_project
        return convert(
            project,
            nicokara_tags=nicokara_tags,
            software_compensation_ms=int(software_compensation_ms),
            base_dir=base_dir,
            singer_guide_each_line=singer_guide_each_line,
        )
