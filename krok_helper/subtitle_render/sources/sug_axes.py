"""SUG 输出重载。按工程、编辑轴和分组 ID 迁移本地编辑。

仅旧工程记录缺少 ID 时，才按唯一名称或唯一歌手集合匹配。独立追加的
SUG 包含全部输出，作为主字幕加载时则由主槽位承接工程级主输出。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.sources.reload import (
    TrackReloadMerge,
    merge_reloaded_track,
)
from krok_helper.subtitle_render.sources.sug import SugAxisTrack, match_legacy_sug_output


@dataclass
class AxisSlotState:
    """一个轴槽位（主字幕或某个副字幕源）的当前源侧状态。"""

    track: TimingTrack
    """当前轨道，可能叠加了渲染器本地编辑。"""

    baseline: TimingTrack | None
    """上一次接受的源解析（无本地编辑）；缺省时退化为 ``track``。"""

    name: str | None = None
    """分组名；主槽位与未分轴副源为 ``None``。"""

    singer_ids: frozenset[str] | None = None
    """轴的歌手集合；``None`` = 未过滤（整份内容）。"""

    @property
    def source_id(self) -> tuple[str, str, str | None] | None:
        return self.track.sug_source_id


@dataclass(frozen=True)
class AxisExtraAddition:
    """重载后新出现、需要追加为副字幕源的轴。"""

    name: str
    singer_ids: frozenset[str] | None
    track: TimingTrack
    baseline: TimingTrack | None = None


@dataclass(frozen=True)
class AxisExtraUpdate:
    """一个已匹配副字幕源的就地更新：合并结果 + 纯解析候选。"""

    index: int
    merge: TrackReloadMerge
    candidate: TimingTrack
    """本次接受的源解析（无本地编辑）；应用后成为该源的新基线。"""

    singer_ids: frozenset[str] | None = None
    """匹配到的分组在新文件里的歌手集合；应用时同步为该源的持久化过滤。

    ``None`` = 整份（普通）副源的单轴更新，分组身份不适用。
    """

    name: str | None = None
    """匹配到的分组在新文件里的名字；应用时同步为该源的显示名（改名收敛）。"""


@dataclass(frozen=True)
class AxisReloadPlan:
    """一次 ``.sug`` 重载的完整应用计划。"""

    primary_merge: TrackReloadMerge | None = None
    extra_updates: tuple[AxisExtraUpdate, ...] = ()
    extra_additions: tuple[AxisExtraAddition, ...] = ()
    removed_extra_indices: tuple[int, ...] = ()
    conflicts: tuple[str, ...] = ()
    structure_changed: bool = False

    @property
    def changed(self) -> bool:
        return bool(
            self.primary_merge is not None
            or self.extra_updates
            or self.extra_additions
            or self.removed_extra_indices
        )

    @property
    def timing_only(self) -> bool:
        merges = (
            ((self.primary_merge,) if self.primary_merge is not None else ())
            + tuple(update.merge for update in self.extra_updates)
        )
        return bool(merges) and all(merge.timing_only for merge in merges)


def _merge_slot(
    slot: AxisSlotState,
    candidate: TimingTrack,
    style: Style | None = None,
) -> TrackReloadMerge:
    baseline = slot.baseline if slot.baseline is not None else slot.track
    return merge_reloaded_track(slot.track, baseline, candidate, style=style)


def _merge_if_changed(
    slot: AxisSlotState,
    candidate: TimingTrack,
    style: Style | None = None,
) -> TrackReloadMerge | None:
    merge = _merge_slot(slot, candidate, style)
    return merge if merge.structure_changed or merge.track != slot.track else None


def plan_single_axis_reload(
    *,
    primary: AxisSlotState | None,
    candidates: Mapping[frozenset[str] | None, TimingTrack],
    extra_slots: list[tuple[int, AxisSlotState]],
    style: Style | None = None,
) -> AxisReloadPlan:
    """按工程保存的歌手范围分别合并单轴字幕。None 对应整份字幕。"""
    primary_merge = (
        _merge_if_changed(primary, candidates[primary.singer_ids], style)
        if primary is not None
        else None
    )
    extra_updates = []
    for index, slot in extra_slots:
        track = candidates[slot.singer_ids]
        merge = _merge_if_changed(slot, track, style)
        if merge is not None:
            extra_updates.append(AxisExtraUpdate(index, merge, track, singer_ids=slot.singer_ids))
    merges = _plan_merges(primary_merge, extra_updates)
    return AxisReloadPlan(
        primary_merge=primary_merge,
        extra_updates=tuple(extra_updates),
        conflicts=tuple(
            dict.fromkeys(conflict for merge in merges for conflict in merge.conflicts)
        ),
        structure_changed=any(merge.structure_changed for merge in merges),
    )


def plan_split_axis_reload(
    *,
    primary: AxisSlotState | None,
    primary_axis: SugAxisTrack,
    axis_extra_slots: list[tuple[int, AxisSlotState]],
    axes: list[SugAxisTrack],
    style: Style | None = None,
) -> AxisReloadPlan:
    """Match by persistent identity, including promotion or demotion of the primary."""
    # Older partial bindings only held secondary groups. A newly appended
    # SUG always owns the complete output set, including its primary.
    if primary is None and not any(slot.source_id for _, slot in axis_extra_slots):
        axes = [axis for axis in axes if not axis.is_primary]
    slots = list(axis_extra_slots)
    if primary is not None:
        slots.insert(0, (-1, primary))
    matched = {}
    # Reserve known IDs before handling older snapshots without source identity.
    for index, slot in sorted(slots, key=lambda pair: pair[1].source_id is None):
        if (index == -1 and slot.source_id is None and not slot.name
                and slot.singer_ids is None and len(axes) == 1):
            position = 0
        else:
            position = _match_axis_candidate(axes, set(matched), slot)
        if position is not None and position not in matched:
            matched[position] = (index, slot)

    primary_merge = None
    extra_updates = []
    additions = []
    retained = set()
    conflicts = []
    for pos, axis in enumerate(axes):
        is_main = primary is not None and axis is primary_axis
        old_index, slot = matched.get(pos, (None, None))
        ids = axis.singer_ids if axis.is_split else None
        if slot is None:
            if is_main:
                primary_merge = TrackReloadMerge(axis.track, structure_changed=True)
            else:
                additions.append(AxisExtraAddition(axis.name, ids, axis.track))
            continue
        merge = _merge_slot(slot, axis.track, style)
        changed = (
            merge.structure_changed or merge.track != slot.track
            or slot.source_id != axis.track.sug_source_id
            or (slot.name is not None and slot.name != axis.name)
            or ((slot.singer_ids is not None or old_index != -1) and slot.singer_ids != ids)
        )
        if is_main:
            if changed or old_index != -1:
                primary_merge = merge
        elif old_index == -1:
            conflicts.extend(merge.conflicts)
            additions.append(AxisExtraAddition(axis.name, ids, merge.track, axis.track))
        else:
            retained.add(old_index)
            if changed:
                extra_updates.append(AxisExtraUpdate(old_index, merge, axis.track, ids, axis.name))

    removed_extra_indices = [i for i, _ in axis_extra_slots if i not in retained]
    consumed = {index for index, _ in matched.values()}
    for index, slot in slots:
        if index not in consumed:
            conflicts.extend(_merge_slot(slot, TimingTrack(), style).conflicts)
            if slot.baseline and slot.track.display_timing != slot.baseline.display_timing:
                conflicts.append(slot.name or "SUG")
    merges = _plan_merges(primary_merge, extra_updates)
    return AxisReloadPlan(
        primary_merge=primary_merge,
        extra_updates=tuple(extra_updates),
        extra_additions=tuple(additions),
        removed_extra_indices=tuple(removed_extra_indices),
        conflicts=tuple(conflicts) + tuple(
            dict.fromkeys(conflict for merge in merges for conflict in merge.conflicts)
        ),
        structure_changed=bool(
            additions
            or removed_extra_indices
            or any(merge.structure_changed for merge in merges)
        ),
    )


def _plan_merges(
    primary_merge: TrackReloadMerge | None,
    extra_updates: list[AxisExtraUpdate] | tuple[AxisExtraUpdate, ...],
) -> tuple[TrackReloadMerge, ...]:
    return (
        ((primary_merge,) if primary_merge is not None else ())
        + tuple(update.merge for update in extra_updates)
    )


def combine_axis_reload_plans(
    base: AxisReloadPlan, extra: AxisReloadPlan
) -> AxisReloadPlan:
    """把一份补充计划并入基础计划（要求两者更新的槽位互不相交）。

    用于同一 ``.sug`` 文件同时挂着分轴副源与整份（普通）副源的热重载：
    分轴槽位走 ``plan_split_axis_reload``，整份槽位用整份候选走
    ``plan_single_axis_reload``，再合并成一份计划统一应用。
    """

    return AxisReloadPlan(
        primary_merge=base.primary_merge or extra.primary_merge,
        extra_updates=base.extra_updates + extra.extra_updates,
        extra_additions=base.extra_additions + extra.extra_additions,
        removed_extra_indices=(
            base.removed_extra_indices + extra.removed_extra_indices
        ),
        conflicts=tuple(dict.fromkeys(base.conflicts + extra.conflicts)),
        structure_changed=base.structure_changed or extra.structure_changed,
    )


def _match_axis_candidate(
    candidates: list[SugAxisTrack],
    matched_positions: set[int],
    slot: AxisSlotState,
) -> int | None:
    """Never fall back to a display name when a persistent ID is known."""
    if slot.source_id is not None:
        return next(
            (i for i, axis in enumerate(candidates)
             if axis.track.sug_source_id == slot.source_id and i not in matched_positions),
            None,
        )
    position = match_legacy_sug_output([axis.spec for axis in candidates], slot.name, slot.singer_ids)
    return position if position not in matched_positions else None
