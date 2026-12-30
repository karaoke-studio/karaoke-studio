"""SUG project adapter for the subtitle renderer.

The renderer uses :class:`~krok_helper.subtitle_render.domain.models.TimingTrack` as
its source-neutral timing model.  This module maps StrangeUtaGame ``.sug``
projects directly into that model, avoiding a lossy/temporary Nicokara LRC
export step in the host workflow.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from strange_uta_game.backend.domain.models import (
    RUBY_PAUSE_SENTINEL,
    get_ruby_pause_char,
    pause_char_variants,
)
from strange_uta_game.backend.infrastructure.persistence.sug_io import SugParseError, SugProjectParser

from krok_helper.messages import SourceMessage
from krok_helper.subtitle_render.domain.timing import (
    RubyAnnotation,
    TimingChar,
    TimingLine,
    TimingTrack,
    TimingTrackMeta,
    apply_head_offset,
    normalize_combining_chars,
    normalize_reversed_wipe_lines,
)
from krok_helper.subtitle_render.sources.subtitles import (
    _blank_after_variation_strip,
    _emoji_guide_symbol,
    _line_text_indices,
    _parse_emoji_specs,
    _shift_ruby_char_targets,
)

_DEFAULT_PLACEHOLDER_SINGER_NAMES = {"未命名", "Untitled"}


@dataclass(frozen=True)
class SugAxisSpec:
    """A normalized SUG output (whole editing track or singer group).

    Semantics mirror SUG's embedded ``_build_axis_plan`` snapshot: an empty
    singer list is materialized to every *enabled* singer, invalid ids are
    dropped, and exactly one group is primary (first flag wins; nobody
    flagged → first group).
    """

    name: str
    singer_ids: frozenset[str]
    is_primary: bool


@dataclass(frozen=True)
class SugAxisTrack:
    """One axis of a ``.sug`` split: the group identity plus its track."""

    spec: SugAxisSpec
    track: TimingTrack
    is_split: bool = False
    """多编辑轴或显式分组时为 True，单轴未分组时为 False。"""

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def is_primary(self) -> bool:
        return self.spec.is_primary

    @property
    def singer_ids(self) -> frozenset[str]:
        return self.spec.singer_ids


@dataclass(frozen=True)
class SugSnapshot:
    """One parse shared by every primary and secondary source of a project load."""

    project: Any
    tags: Mapping[str, Any] | None
    outputs: dict[tuple[str, str, str | None], SugAxisSpec]

    @classmethod
    def read(cls, path: Path) -> SugSnapshot:
        try:
            project, extras = SugProjectParser.load_with_extras(str(path))
        except SugParseError as exc:
            raise ValueError(f"{path}: {exc}") from exc
        tags = extras.get("nicokara_tags") if isinstance(extras, dict) else None
        return cls(project, tags, _sug_outputs(project))

    def track(
        self,
        source_id: tuple[str, str, str | None],
        *,
        software_compensation_ms: int,
        base_dir: Path | None,
        singer_guide_each_line: bool = False,
    ) -> TimingTrack:
        spec = self.outputs.get(source_id)
        if spec is None:
            raise ValueError(SourceMessage("字幕源不存在"))
        track = timing_track_from_sug_project(
            self.project.for_track(source_id[1]),
            nicokara_tags=self.tags,
            software_compensation_ms=software_compensation_ms,
            base_dir=base_dir,
            singer_filter=spec.singer_ids if source_id[2] is not None else None,
            singer_guide_each_line=singer_guide_each_line,
        )
        track.sug_source_id = source_id
        return track

    def axes(
        self,
        *,
        software_compensation_ms: int,
        base_dir: Path | None,
        singer_guide_each_line: bool = False,
        guide_overrides: Mapping[tuple[str, str, str | None], bool] | None = None,
    ) -> list[SugAxisTrack]:
        overrides = guide_overrides or {}
        return [
            SugAxisTrack(
                spec=spec,
                track=self.track(
                    source_id,
                    software_compensation_ms=software_compensation_ms,
                    base_dir=base_dir,
                    singer_guide_each_line=overrides.get(source_id, singer_guide_each_line),
                ),
                is_split=len(self.outputs) > 1 or source_id[2] is not None,
            )
            for source_id, spec in self.outputs.items()
        ]


def load_sug_timing_track(
    path: str | Path,
    *,
    software_compensation_ms: int = 0,
    singer_filter: Collection[str] | None = None,
    singer_guide_each_line: bool = False,
    source_id: tuple[str, str, str | None] | None = None,
    snapshot: SugSnapshot | None = None,
) -> TimingTrack:
    """Load a ``.sug`` file and convert it to :class:`TimingTrack`.

    ``software_compensation_ms`` is the timing module's 「软件导出补偿」
    (``export.software_compensation_ms``); passing it replicates what a SUG
    export to LRC would contain.  See
    :func:`timing_track_from_sug_project`.

    ``singer_filter`` restricts the content to one SUG axis group's singer
    ids (Nicokara singer-filter semantics); ``None`` keeps everything.
    """

    source_path = Path(path)
    snapshot = snapshot or SugSnapshot.read(source_path)
    if source_id is not None:
        return snapshot.track(
            source_id,
            software_compensation_ms=software_compensation_ms,
            base_dir=source_path.parent,
            singer_guide_each_line=singer_guide_each_line,
        )
    project = snapshot.project
    return timing_track_from_sug_project(
        project.for_track(project.primary_track_id),
        nicokara_tags=snapshot.tags,
        software_compensation_ms=software_compensation_ms,
        base_dir=source_path.parent,
        singer_filter=singer_filter,
        singer_guide_each_line=singer_guide_each_line,
    )


def load_sug_axis_tracks(
    path: str | Path, *, software_compensation_ms: int = 0, singer_guide_each_line: bool = False
) -> list[SugAxisTrack]:
    """Load every editing track and its groups, primary output first."""

    source_path = Path(path)
    return SugSnapshot.read(source_path).axes(
        software_compensation_ms=software_compensation_ms,
        base_dir=source_path.parent,
        singer_guide_each_line=singer_guide_each_line,
    )


def sug_axis_specs_from_project(project: Any) -> list[SugAxisSpec]:
    """Return the same ordered outputs used by file import and reload."""
    return list(_sug_outputs(project).values())


def sug_axis_tracks_from_project(
    project: Any,
    *,
    nicokara_tags: Mapping[str, Any] | None = None,
    software_compensation_ms: int = 0,
    base_dir: Path | None = None,
    singer_guide_each_line: bool = False,
) -> list[SugAxisTrack]:
    """Convert one SUG ``Project`` into per-axis :class:`TimingTrack`s.

    The primary group's track comes first regardless of ``axis_groups``
    order so callers can map it onto the renderer's 主字幕 slot directly;
    remaining groups keep their project order.
    """

    return SugSnapshot(project, nicokara_tags, _sug_outputs(project)).axes(
        software_compensation_ms=software_compensation_ms,
        base_dir=base_dir,
        singer_guide_each_line=singer_guide_each_line,
    )


def match_legacy_sug_output(
    candidates: list[SugAxisSpec], name: str | None, singer_ids: frozenset[str] | None
) -> int | None:
    """A legacy binding may only identify an output by a unique name or singer set."""
    for key, value in (("name", name), ("singer_ids", singer_ids)):
        if value is None:
            continue
        matches = [i for i, spec in enumerate(candidates) if getattr(spec, key) == value]
        if len(matches) == 1:
            return matches[0]
    return None


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def saved_sug_source_id(value: object) -> tuple[str, str, str | None]:
    """Validate a serialized binding. An invalid ID must never trigger legacy matching."""
    if (
        not isinstance(value, (tuple, list))
        or len(value) != 3
        or not _valid_id(value[0])
        or not _valid_id(value[1])
        or (value[2] is not None and not _valid_id(value[2]))
    ):
        raise ValueError(SourceMessage("SUG 工程、歌词轴或分组的 ID 缺失或重复。"))
    return value[0], value[1], value[2]


def _sug_outputs(project: Any) -> dict[tuple[str, str, str | None], SugAxisSpec]:
    """Ordered, validated file and snapshot identities. Never consult the active editor."""
    # Importing SUG's application package also loads its exporters and AI
    # timing services, which the subtitle page must not pay for at startup.
    from strange_uta_game.backend.application.track_output import group_singer_ids, output_sources

    tracks = project.tracks
    if (
        not tracks
        or not _valid_id(project.id)
        or any(not _valid_id(t.id) for t in tracks)
        or len({t.id for t in tracks}) != len(tracks)
    ):
        raise ValueError(SourceMessage("SUG 工程、歌词轴或分组的 ID 缺失或重复。"))
    specs = {}
    for index, output in enumerate(output_sources(project), 1):
        group = output.group
        source_id = (project.id, output.track.id, group.id if group else None)
        if (group and not _valid_id(group.id)) or source_id in specs:
            raise ValueError(SourceMessage("SUG 工程、歌词轴或分组的 ID 缺失或重复。"))
        name = output.name if len(tracks) > 1 or group is None else group.name
        specs[source_id] = SugAxisSpec(
            str(name or "").strip() or f"轴{index}",
            frozenset(group_singer_ids(project, group) or ()),
            output.primary,
        )
    return specs


def timing_track_from_sug_project(
    project: Any,
    *,
    nicokara_tags: Mapping[str, Any] | None = None,
    software_compensation_ms: int = 0,
    base_dir: Path | None = None,
    singer_filter: Collection[str] | None = None,
    singer_guide_each_line: bool = False,
) -> TimingTrack:
    """Convert a StrangeUtaGame ``Project`` object to :class:`TimingTrack`.

    The conversion is intentionally semantic rather than text-based:

    - SUG ``Character.timestamps`` become ``TimingChar.start_ms``.
    - SUG ``sentence_end_ts`` becomes line end / pause-release timing.
    - SUG ``Ruby.parts`` become ``RubyAnnotation.reading_parts``.
    - SUG singers become both line singer labels and per-char role labels so
      the existing role styling path can address them.

    Timing is assembled exactly the way SUG's own export pipeline does, in
    three additive, individually clamped steps:

    1. the project's ``global_offset_ms`` (「导出偏移」) is always baked into
       every timestamp — ``max(0, raw + offset)``, mirroring
       ``Character.set_offset``;
    2. ``software_compensation_ms`` (「软件导出补偿」，``export_service``
       applies it to every format except ``.sug`` at export time) is then
       added on top — ``max(0, shifted + compensation)``;
    3. the nicokara tag ``head_offset`` (``@HeadOffset``) is finally baked
       into each line's head timestamps — only the first timestamped char of
       every line moves (see :func:`apply_head_offset`), matching what any
       downstream karaoke renderer consuming a SUG-exported LRC would do.

    Step 2 exists because ``.sug`` stores uncompensated timestamps; a SUG
    LRC export shifts them by the module's current setting, and reading the
    project directly should be able to match that.  The compensation never
    touches ``meta.offset_ms`` (LRC ``@Offset``) or ``style.timing_offset_ms``
    — those stay independent and cumulative.

    ``singer_filter`` restricts the track to one axis group (SUG 分色分轴).
    Content follows the Nicokara exporter's singer filter: a line survives
    when the sentence singer or any character singer is in the set (blank
    lines always survive), and characters outside the set are dropped from
    surviving lines.  Dropped characters never perturb timing — anchors,
    spread intervals, and line ends are still computed over the full
    project, so every kept element keeps the exact timing it has in the
    unsplit track.  A ruby group is kept only when every character it
    covers survives.
    """

    offset_ms = int(getattr(project, "global_offset_ms", 0) or 0)
    singers = list(getattr(project, "singers", []) or [])
    singer_by_id = {str(getattr(singer, "id")): singer for singer in singers}
    singer_index_by_id = {
        str(getattr(singer, "id")): index for index, singer in enumerate(singers)
    }
    default_singer_id = _default_singer_id(singers)
    ruby_pause_texts = _ruby_pause_texts()
    axis_singer_ids = (
        frozenset(str(sid) for sid in singer_filter) if singer_filter is not None else None
    )

    lines: list[TimingLine] = []
    rubies: list[RubyAnnotation] = []
    sentences = list(getattr(project, "sentences", []) or [])
    previous_source_chars: list[Any] | None = None
    previous_sentence_singer_id: str | None = None
    for sentence_index, sentence in enumerate(sentences):
        chars = list(getattr(sentence, "characters", []) or [])
        # Mirror SUG nicokara exporter's line-tail rule (87dd5190): trailing
        # chars with no timestamps at all (start + pause release) and blank
        # after stripping variation selectors are dropped, so they cannot
        # claim wipe anchors or line width.  Spaces carrying their own
        # timestamps stay, mid-line whitespace is untouched.
        while chars:
            tail = chars[-1]
            if (
                getattr(tail, "timestamps", None)
                or getattr(tail, "sentence_end_ts", None) is not None
                or not _blank_after_variation_strip(str(getattr(tail, "char", "")))
            ):
                break
            chars.pop()
        if _is_blank_sentence(chars):
            lines.append(
                TimingLine(
                    is_blank=True,
                    singer_label=None,
                    singer_id=None,
                    track_line_index=len(lines),
                )
            )
            previous_source_chars = None
            continue

        if axis_singer_ids is not None and not _sentence_in_axis(
            getattr(sentence, "singer_id", ""),
            chars,
            axis_singer_ids,
            default_singer_id,
            singer_by_id,
        ):
            previous_source_chars = None
            continue

        line_singer_id = _effective_singer_id(
            getattr(sentence, "singer_id", ""), default_singer_id
        )
        line_singer = singer_by_id.get(line_singer_id or "")
        line_singer_label = _singer_name(line_singer)
        line_singer_index = (
            singer_index_by_id.get(line_singer_id or "")
            if line_singer_id and line_singer_label is not None
            else None
        )

        line_chars = _timing_chars_for_sentence(
            chars=chars,
            offset_ms=offset_ms,
            project=project,
            sentence_index=sentence_index,
            sentence_singer_id=getattr(sentence, "singer_id", ""),
            default_singer_id=default_singer_id,
            singer_by_id=singer_by_id,
            axis_singer_ids=axis_singer_ids,
        )
        line_end_ms = _group_end_ms(
            chars, len(chars), offset_ms, project, sentence_index
        )
        kept_positions = kept_axis_char_positions(
            chars,
            getattr(sentence, "singer_id", ""),
            default_singer_id,
            singer_by_id,
            axis_singer_ids,
        )
        if (
            previous_source_chars is not None
            and lines
            and previous_sentence_singer_id == line_singer_id
        ):
            _spread_cross_sentence_prefix(
                previous_source_chars,
                lines[-1],
                chars,
                line_chars,
                offset_ms,
                previous_positions=kept_axis_char_positions(
                    previous_source_chars,
                    getattr(sentences[sentence_index - 1], "singer_id", ""),
                    default_singer_id,
                    singer_by_id,
                    axis_singer_ids,
                ),
                current_positions=kept_positions,
                rubies=rubies,
            )
        if line_end_ms is None and kept_positions:
            # 分轴剔除行尾字符后，被剔除的字符仍须像未拆分轨道里那样终止
            # 本行：全项目探不到行末锚点（行尾无停顿点且后续无时间戳）时，
            # 用最后一个保留字符的半开区间末再探一次。否则渲染层的行末回退
            # 塌缩到末字起点，注音窗口起点与之相重的注音会整条失效。
            last_kept_end = max(kept_positions) + 1
            if last_kept_end < len(chars):
                line_end_ms = _group_end_ms(
                    chars, last_kept_end, offset_ms, project, sentence_index
                )

        rubies.extend(
            _ruby_annotations_for_sentence(
                chars,
                offset_ms,
                project,
                sentence_index,
                ruby_pause_texts,
                # The line this sentence is about to occupy.  Blank sentences
                # append a placeholder line too, so this stays in step.
                line_index=len(lines),
                kept_char_positions=kept_positions,
                line_chars=line_chars,
                line_end_ms=line_end_ms,
            )
        )
        identity = (
            getattr(project, "id", None),
            getattr(project, "active_track_id", None),
            getattr(sentence, "id", None),
        )
        lines.append(
            TimingLine(
                chars=line_chars,
                end_ms=line_end_ms,
                singer_label=line_singer_label,
                singer_id=line_singer_index,
                is_blank=not line_chars,
                sug_line_id=identity if line_chars and all(map(_valid_id, identity)) else None,
                track_line_index=len(lines),
            )
        )
        previous_source_chars = chars
        previous_sentence_singer_id = line_singer_id

    metadata = getattr(project, "metadata", None)
    tags = nicokara_tags if isinstance(nicokara_tags, Mapping) else {}
    track = TimingTrack(
        meta=TimingTrackMeta(
            # Nicokara 标签是导出时的显式元数据；有值时优先于项目属性。
            # 这也覆盖“从 LRC 导入后标签已解析、但 ProjectMetadata 仍为空”
            # 的常见路径。标签为空时则保留 SUG 项目自己的元数据。
            title=_tag_text(tags, "title")
            or _optional_text(getattr(metadata, "title", None)),
            artist=_tag_text(tags, "artist")
            or _optional_text(getattr(metadata, "artist", None)),
            album=_tag_text(tags, "album")
            or _optional_text(getattr(metadata, "album", None)),
            tagging_by=_tag_text(tags, "tagging_by"),
            silence_ms=_tag_int(tags, "silence_ms"),
            # ``global_offset_ms`` 已在构建本轨道时加算进所有检查点、行尾
            # 与 ruby 位置；软件导出补偿随后独立叠加。无论补偿多少，这里都
            # 保持 0 —— LRC ``@Offset`` 与 ``style.timing_offset_ms`` 是独立
            # 的叠加偏移，不能被覆盖。``@HeadOffset`` 不同：它只作用于行首
            # 时间戳（见 :func:`apply_head_offset`），原值记录在此供追溯。
            offset_ms=0,
            head_offset_ms=_tag_int(tags, "head_offset"),
            custom=_custom_tag_lines(tags.get("custom")),
        ),
        lines=lines,
        rubies=rubies,
    )
    _apply_software_compensation(track, software_compensation_ms)
    # 组合浊点（テ+゙ 分解形）并入基字单元格：SUG 按码点存字符，分解形浊点
    # 会独立成格、逐字排版撑出大片空隙（issue #14）。注音目标下标与
    # @Emoji 行内符号键随合并平移，注音文本同轮 NFC。
    normalize_combining_chars(track)
    # 先判断原始时间是否严格逆序。头像和首字同刻，提前插入会打断严格递减。
    normalize_reversed_wipe_lines(track)
    _apply_sug_emoji_guides(track, base_dir, singer_guide_each_line=singer_guide_each_line)
    # @HeadOffset 在逆序理顺之后烘焙，逆序行镜像出的「行首字」才是正确目标。
    apply_head_offset(track)
    return track


def _apply_sug_emoji_guides(
    track: TimingTrack, base_dir: Path | None, *, singer_guide_each_line: bool
) -> None:
    """在歌手切换处插入 ``@Emoji`` 头像，可选在每行开头重复显示。

    ``.sug`` 没有 ``【歌手名】`` 文本标签——歌手是逐字数据，SUG 导出 LRC
    时才写成标签。这里复刻导出器的默认插入规则（演唱者变化处插标签、纯空白
    段跳过、标签跨行延续），再按 LRC 同一语义原位换成头像：头像插在该歌手
    首个字符之前、起点与该字符相同。无名（默认占位）歌手没有标签，也不插；
    ``.sug`` 未保存过 @Emoji 配置时（custom 为空）行为与原先完全一致。

    与 LRC 路径对齐的两条补充口径：

    - 普通触发字符（``@Emoji=♪,...`` 替换词）在正文字符上原位替换图片，
      不插新字符、打轴时间不变（LRC 侧 :func:`_line_text_indices` 同款）；
    - 触发词同时接受 ``【歌手名】`` 与裸名 ``歌手名`` 两种形式（SUG 分轴
      导出的 @Emoji 过滤本就按两种形式认定归属，见
      ``export_interface._build_axis_tag_data``）。
    """
    if base_dir is None:
        return
    specs = _parse_emoji_specs(track.meta.custom, base_dir)
    if not specs:
        return
    specs_by_trigger = {str(spec["trigger"]): spec for spec in specs}
    prev_label: str | None = None
    for row, line in enumerate(track.lines):
        if line.is_blank or not line.chars:
            continue
        if singer_guide_each_line:
            prev_label = None
        # 普通触发字符：正文里与触发串整字相等的字符原位换成头像（不插字符、
        # 不改下标）；后续标签插入的键位平移会把它们一并挪到正确位置。
        for trigger, spec in specs_by_trigger.items():
            if not trigger:
                continue
            for index in _line_text_indices(line, trigger):
                line.inline_guide_symbols[index] = _emoji_guide_symbol(
                    spec, anchored=False
                )
        # 先按原始下标划分同一歌手的连续段，再按累计偏移插入，避免边插边走错位。
        runs: list[tuple[int, int, str | None]] = []
        index = 0
        while index < len(line.chars):
            label = line.chars[index].role_label
            run_end = index
            while run_end < len(line.chars) and line.chars[run_end].role_label == label:
                run_end += 1
            runs.append((index, run_end, label))
            index = run_end

        offset = 0
        for start, end, label in runs:
            if label is not None and label != prev_label and any(
                not char.text.isspace()
                for char in line.chars[start + offset : end + offset]
            ):
                spec = specs_by_trigger.get(f"【{label}】") or specs_by_trigger.get(
                    label
                )
                if spec is not None:
                    insert_index = start + offset
                    line.inline_guide_symbols = {
                        (key + 1 if key >= insert_index else key): symbol
                        for key, symbol in line.inline_guide_symbols.items()
                    }
                    line.chars.insert(
                        insert_index,
                        TimingChar(
                            text=f"【{label}】",
                            start_ms=line.chars[insert_index].start_ms,
                            role_label=label,
                        ),
                    )
                    line.inline_guide_symbols[insert_index] = _emoji_guide_symbol(
                        spec, anchored=False
                    )
                    _shift_ruby_char_targets(track, row, insert_index)
                    offset += 1
            prev_label = label


def _apply_software_compensation(track: TimingTrack, compensation_ms: int) -> None:
    """在已构建的轨道上叠加「软件导出补偿」，与 ``export_service`` 同口径。

    SUG 导出时对 ``global_timestamps`` 做 ``max(0, ts + compensation)``；
    这里的绝对时间字段正是那些值在 :class:`TimingTrack` 里的落点。mora 级
    ``reading_part_ms`` 是相对值、``meta`` 是源文件元数据，都不参与平移。
    """

    try:
        compensation = int(compensation_ms)
    except (TypeError, ValueError):
        return
    if compensation == 0:
        return

    def shift(value: int | None) -> int | None:
        return None if value is None else max(0, int(value) + compensation)

    for line in track.lines:
        line.end_ms = shift(line.end_ms)
        for ch in line.chars:
            ch.start_ms = max(0, int(ch.start_ms) + compensation)
            ch.pause_release_ms = shift(ch.pause_release_ms)
            ch.source_span_start_ms = shift(ch.source_span_start_ms)
            ch.source_span_end_ms = shift(ch.source_span_end_ms)
    for ruby in track.rubies:
        ruby.pos_start_ms = max(0, int(ruby.pos_start_ms) + compensation)
        ruby.pos_end_ms = max(0, int(ruby.pos_end_ms) + compensation)


def _tag_text(tags: Mapping[str, Any], key: str) -> str | None:
    return _optional_text(tags.get(key))


def _tag_int(tags: Mapping[str, Any], key: str) -> int:
    try:
        return int(tags.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _custom_tag_lines(value: object) -> list[str]:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = value
    else:
        return []
    return [text for item in values if (text := str(item).strip())]


def _timing_chars_for_sentence(
    *,
    chars: list[Any],
    offset_ms: int,
    project: Any,
    sentence_index: int,
    sentence_singer_id: object,
    default_singer_id: str | None,
    singer_by_id: dict[str, Any],
    axis_singer_ids: frozenset[str] | None = None,
) -> list[TimingChar]:
    timed_indices = [
        index
        for index, ch in enumerate(chars)
        if _offset_timestamps(getattr(ch, "timestamps", []) or [], offset_ms)
    ]
    if not timed_indices:
        return []

    result: list[TimingChar] = []
    first_timed_index = timed_indices[0]
    if first_timed_index > 0:
        first_start_ms = _first_timestamp(chars[first_timed_index], offset_ms)
        prefix_start_ms = _previous_sentence_boundary_ms(
            project, sentence_index, offset_ms
        )
        if first_start_ms is not None:
            if prefix_start_ms is None or prefix_start_ms > first_start_ms:
                prefix_start_ms = first_start_ms
            result.extend(
                _timing_chars_for_span(
                    chars=chars,
                    start_index=0,
                    end_index=first_timed_index,
                    span_start_ms=prefix_start_ms,
                    span_end_ms=first_start_ms,
                    offset_ms=offset_ms,
                    sentence_singer_id=sentence_singer_id,
                    default_singer_id=default_singer_id,
                    singer_by_id=singer_by_id,
                    has_following_anchor=True,
                    axis_singer_ids=axis_singer_ids,
                )
            )
    for timed_index_position, timed_index in enumerate(timed_indices):
        group_start = timed_index
        group_end = (
            timed_indices[timed_index_position + 1]
            if timed_index_position + 1 < len(timed_indices)
            else len(chars)
        )
        anchor_start_ms = _first_timestamp(chars[timed_index], offset_ms)
        if anchor_start_ms is None:
            continue
        has_following_anchor = timed_index_position + 1 < len(timed_indices)

        cursor = group_start
        span_start_ms = anchor_start_ms
        while cursor < group_end:
            span_end_index = group_end
            span_end_ms = _group_end_ms(
                chars, group_end, offset_ms, project, sentence_index
            )
            ended_by_sentence = False
            for boundary_index in range(cursor, group_end):
                boundary_ch = chars[boundary_index]
                boundary_end_ms = _offset_optional(
                    getattr(boundary_ch, "sentence_end_ts", None), offset_ms
                )
                if (
                    bool(getattr(boundary_ch, "is_sentence_end", False))
                    and boundary_end_ms is not None
                ):
                    span_end_index = boundary_index + 1
                    span_end_ms = boundary_end_ms
                    ended_by_sentence = True
                    break

            group_items = [
                (index, ch, text)
                for index, ch in enumerate(chars[cursor:span_end_index], start=cursor)
                if (text := str(getattr(ch, "char", "")))
                and (
                    axis_singer_ids is None
                    or _axis_char_singer_id(
                        ch,
                        sentence_singer_id,
                        default_singer_id,
                        singer_by_id,
                    )
                    in axis_singer_ids
                )
            ]
            if not group_items:
                cursor = span_end_index
                if ended_by_sentence and span_end_ms is not None:
                    span_start_ms = span_end_ms
                    continue
                break

            starts = _spread_text_starts(span_start_ms, span_end_ms, len(group_items))
            shared_span = (
                len(group_items) > 1
                and span_end_ms is not None
                and span_end_ms > span_start_ms
            )

            for local_index, (_index, ch, text) in enumerate(group_items):
                sentence_end_ms = _offset_optional(
                    getattr(ch, "sentence_end_ts", None), offset_ms
                )
                ch_singer_id = _effective_singer_id(
                    getattr(ch, "singer_id", "") or sentence_singer_id,
                    default_singer_id,
                )
                ch_singer = singer_by_id.get(ch_singer_id or "")
                ch_checkpoints = _offset_timestamps(
                    getattr(ch, "timestamps", []) or [], offset_ms
                )
                result.append(
                    TimingChar(
                        text=text,
                        start_ms=starts[local_index],
                        checkpoint_ms=ch_checkpoints or None,
                        explicit_start=bool(ch_checkpoints)
                        or (local_index == 0 and cursor > group_start),
                        explicit_end=(
                            bool(getattr(ch, "is_sentence_end", False))
                            and sentence_end_ms is not None
                        )
                        or (local_index == len(group_items) - 1 and has_following_anchor),
                        pause_release_ms=(
                            sentence_end_ms
                            if bool(getattr(ch, "is_sentence_end", False))
                            else None
                        ),
                        role_label=_singer_name(ch_singer),
                        source_span_start_ms=span_start_ms if shared_span else None,
                        source_span_end_ms=span_end_ms if shared_span else None,
                        source_span_index=local_index if shared_span else 0,
                        source_span_count=len(group_items) if shared_span else 1,
                    )
                )

            cursor = span_end_index
            if ended_by_sentence and span_end_ms is not None:
                span_start_ms = span_end_ms
                continue
            break
    return result


def _timing_chars_for_span(
    *,
    chars: list[Any],
    start_index: int,
    end_index: int,
    span_start_ms: int,
    span_end_ms: int | None,
    offset_ms: int,
    sentence_singer_id: object,
    default_singer_id: str | None,
    singer_by_id: dict[str, Any],
    has_following_anchor: bool,
    axis_singer_ids: frozenset[str] | None = None,
) -> list[TimingChar]:
    """Map one source-character span without moving its boundary anchor.

    SUG treats characters before the first checkpoint as the tail of the
    preceding interval.  They must therefore occupy the interval *ending* at
    the first checkpoint; including them in the first checkpoint's following
    span shifts that checkpoint and every ruby bound to it to the right.
    """

    items = [
        (index, ch, text)
        for index, ch in enumerate(chars[start_index:end_index], start=start_index)
        if (text := str(getattr(ch, "char", "")))
        and (
            axis_singer_ids is None
            or _axis_char_singer_id(
                ch,
                sentence_singer_id,
                default_singer_id,
                singer_by_id,
            )
            in axis_singer_ids
        )
    ]
    starts = _spread_text_starts(span_start_ms, span_end_ms, len(items))
    shared_span = (
        len(items) > 1
        and span_end_ms is not None
        and span_end_ms > span_start_ms
    )
    result: list[TimingChar] = []
    for local_index, (_index, ch, text) in enumerate(items):
        sentence_end_ms = _offset_optional(
            getattr(ch, "sentence_end_ts", None), offset_ms
        )
        ch_singer_id = _effective_singer_id(
            getattr(ch, "singer_id", "") or sentence_singer_id,
            default_singer_id,
        )
        ch_singer = singer_by_id.get(ch_singer_id or "")
        ch_checkpoints = _offset_timestamps(
            getattr(ch, "timestamps", []) or [], offset_ms
        )
        result.append(
            TimingChar(
                text=text,
                start_ms=starts[local_index],
                checkpoint_ms=ch_checkpoints or None,
                explicit_start=bool(ch_checkpoints),
                explicit_end=(
                    bool(getattr(ch, "is_sentence_end", False))
                    and sentence_end_ms is not None
                )
                or (local_index == len(items) - 1 and has_following_anchor),
                pause_release_ms=(
                    sentence_end_ms
                    if bool(getattr(ch, "is_sentence_end", False))
                    else None
                ),
                role_label=_singer_name(ch_singer),
                source_span_start_ms=span_start_ms if shared_span else None,
                source_span_end_ms=span_end_ms if shared_span else None,
                source_span_index=local_index if shared_span else 0,
                source_span_count=len(items) if shared_span else 1,
            )
        )
    return result


def _spread_cross_sentence_prefix(
    previous_source: list[Any],
    previous_line: TimingLine,
    current_source: list[Any],
    current_line_chars: list[TimingChar],
    offset_ms: int,
    *,
    previous_positions: dict[int, int] | None,
    current_positions: dict[int, int] | None,
    rubies: list[RubyAnnotation],
) -> None:
    """Share the final checkpoint's tail with the next line's untimed prefix.

    Source positions, including axis-filtered characters, determine the cuts so
    every axis keeps the same clock as the unsplit project.
    """
    if not previous_source or not previous_line.chars or not current_line_chars:
        return
    previous_anchors = [
        index for index, ch in enumerate(previous_source)
        if getattr(ch, "timestamps", None)
    ]
    current_anchors = [
        index for index, ch in enumerate(current_source)
        if getattr(ch, "timestamps", None)
    ]
    if not previous_anchors or not current_anchors or current_anchors[0] == 0:
        return
    previous_anchor = previous_anchors[-1]
    next_anchor = current_anchors[0]
    if any(getattr(ch, "sentence_end_ts", None) is not None
           for ch in previous_source[previous_anchor:]):
        return
    if any(getattr(ch, "sentence_end_ts", None) is not None for ch in current_source[:next_anchor]):
        return
    start_ms = _offset_timestamps(previous_source[previous_anchor].timestamps, offset_ms)[-1]
    end_ms = _first_timestamp(current_source[next_anchor], offset_ms)
    if end_ms is None or end_ms <= start_ms:
        return
    members = [
        (False, index)
        for index in range(previous_anchor, len(previous_source))
        if str(getattr(previous_source[index], "char", ""))
    ] + [
        (True, index)
        for index in range(next_anchor)
        if str(getattr(current_source[index], "char", ""))
    ]
    if len(members) < 2:
        return
    starts = _spread_text_starts(start_ms, end_ms, len(members))
    boundaries = [*starts, end_ms]

    def positions(source: list[Any], kept: dict[int, int] | None) -> dict[int, int]:
        if kept is not None:
            return kept
        return {
            index: position
            for position, index in enumerate(
                index for index, ch in enumerate(source)
                if str(getattr(ch, "char", ""))
            )
        }

    source_positions = (
        positions(previous_source, previous_positions),
        positions(current_source, current_positions),
    )
    previous_end = None
    for offset, (is_current, source_index) in enumerate(members):
        line_chars = current_line_chars if is_current else previous_line.chars
        mapped = source_positions[is_current].get(source_index)
        if mapped is None or mapped >= len(line_chars):
            continue
        char = line_chars[mapped]
        if is_current or source_index != previous_anchor:
            char.start_ms = boundaries[offset]
        if is_current:
            # Preserve the source cell's end even when the next source cell is
            # removed by an axis filter.
            char.pause_release_ms = boundaries[offset + 1]
        # A cross-line span is already divided here; the line-local width pass
        # must not distribute its old full P..T span a second time.
        char.source_span_start_ms = None
        char.source_span_end_ms = None
        char.source_span_count = 1
        char.source_span_index = 0
        if not is_current:
            previous_end = boundaries[offset + 1]
    if previous_end is not None:
        previous_line.end_ms = previous_end
        for ruby in rubies:
            if (
                ruby.target_line_index == previous_line.track_line_index
                and ruby.target_char_end == len(previous_line.chars)
                and ruby.pos_end_ms == end_ms
            ):
                ruby.pos_end_ms = previous_end


def _ruby_annotations_for_sentence(
    chars: list[Any],
    offset_ms: int,
    project: Any,
    sentence_index: int,
    ruby_pause_texts: tuple[str, ...],
    *,
    line_index: int,
    kept_char_positions: dict[int, int] | None = None,
    line_chars: list[TimingChar] | None = None,
    line_end_ms: int | None = None,
) -> list[RubyAnnotation]:
    result: list[RubyAnnotation] = []
    index = 0
    while index < len(chars):
        ch = chars[index]
        if getattr(ch, "ruby", None) is None:
            index += 1
            continue
        start = index
        index += 1
        while index < len(chars) and bool(
            getattr(chars[index - 1], "linked_to_next", False)
        ):
            index += 1
        end = index
        target_range: tuple[int, int] | None = (start, end)
        if kept_char_positions is not None:
            # 分轴口径：注音覆盖的字符里只要有一个被剔除，注音正文就对不上，
            # 整条丢弃；保留时把源句下标重映射到过滤后的行内字符下标。
            target_range = _remap_ruby_target_range(
                kept_char_positions, start, end
            )
            if target_range is None:
                continue
        ruby = _ruby_annotation_for_group(
            chars,
            start,
            end,
            offset_ms,
            project,
            sentence_index,
            ruby_pause_texts,
            line_index=line_index,
            target_char_range=target_range,
            line_chars=line_chars,
            line_end_ms=line_end_ms,
        )
        if ruby is not None:
            result.append(ruby)
    return result


def _remap_ruby_target_range(
    kept_char_positions: dict[int, int], start: int, end: int
) -> tuple[int, int] | None:
    new_start = kept_char_positions.get(start)
    new_last = kept_char_positions.get(end - 1)
    if new_start is None or new_last is None:
        return None
    for index in range(start, end):
        if index not in kept_char_positions:
            return None
    return (new_start, new_last + 1)


def kept_axis_char_positions(
    chars: list[Any],
    sentence_singer_id: object,
    default_singer_id: str | None,
    singer_by_id: dict[str, Any],
    axis_singer_ids: frozenset[str] | None,
) -> dict[int, int] | None:
    """源句字符下标 → 过滤后行内字符下标的映射；未过滤时返回 ``None``。

    行字符的构建顺序（先按源序、再剔除无文本与组外歌手的字符）在这里独
    立重放一遍，供注音目标下标重映射使用。
    """

    if axis_singer_ids is None:
        return None
    positions: dict[int, int] = {}
    count = 0
    for index, ch in enumerate(chars):
        if not str(getattr(ch, "char", "")):
            continue
        if (
            _axis_char_singer_id(
                ch, sentence_singer_id, default_singer_id, singer_by_id
            )
            not in axis_singer_ids
        ):
            continue
        positions[index] = count
        count += 1
    return positions


def _ruby_annotation_for_group(
    chars: list[Any],
    start: int,
    end: int,
    offset_ms: int,
    project: Any,
    sentence_index: int,
    ruby_pause_texts: tuple[str, ...],
    *,
    line_index: int,
    target_char_range: tuple[int, int] | None = None,
    line_chars: list[TimingChar] | None = None,
    line_end_ms: int | None = None,
) -> RubyAnnotation | None:
    group_chars = chars[start:end]
    start_ms = _first_timestamp(group_chars[0], offset_ms)
    if start_ms is None:
        start_ms = _nearest_previous_timestamp(chars, start, offset_ms)
    if start_ms is None and line_chars and target_char_range is not None:
        target_start, target_end = target_char_range
        if 0 <= target_start < target_end <= len(line_chars):
            start_ms = line_chars[target_start].start_ms
    if start_ms is None:
        return None

    end_ms = _group_end_ms(chars, end, offset_ms, project, sentence_index)
    if end_ms is None:
        end_ms = start_ms
    if (
        line_chars
        and target_char_range is not None
        and _first_timestamp(group_chars[0], offset_ms) is None
        and _nearest_previous_timestamp(chars, start, offset_ms) is None
    ):
        target_end = target_char_range[1]
        target_last = line_chars[target_end - 1]
        if target_last.pause_release_ms is not None:
            end_ms = target_last.pause_release_ms
        elif target_end < len(line_chars):
            end_ms = line_chars[target_end].start_ms
        elif line_end_ms is not None:
            end_ms = line_end_ms

    reading_parts, part_offsets = _ruby_reading_parts_for_group(
        group_chars,
        start_ms,
        offset_ms,
        ruby_pause_texts,
    )
    reading = "".join(reading_parts)
    if not reading and reading_parts:
        reading_parts = [" " for _part in reading_parts]
        reading = "".join(reading_parts)
    if not reading:
        return None
    return RubyAnnotation(
        kanji="".join(str(getattr(ch, "char", "")) for ch in group_chars),
        reading=reading,
        reading_part_ms=part_offsets,
        pos_start_ms=start_ms,
        pos_end_ms=end_ms,
        reading_parts=reading_parts,
        # ``.sug`` stores ruby per character, so the line and group bounds are
        # exact.  Keeping them is what stops a line like ケロケロケロ… from
        # stacking every け on the first ケ once the renderer has to guess by
        # text, and stops an overlapping harmony line's ruby from landing here.
        # 分轴时目标下标按过滤后的行内字符重映射（target_char_range）。
        target_line_index=line_index,
        target_char_start=(
            target_char_range[0] if target_char_range is not None else start
        ),
        target_char_end=(
            target_char_range[1] if target_char_range is not None else end
        ),
    )


def _ruby_reading_parts_for_group(
    group_chars: list[Any],
    start_ms: int,
    offset_ms: int,
    ruby_pause_texts: tuple[str, ...],
) -> tuple[list[str], list[int]]:
    reading_parts: list[str] = []
    current_part: list[str] = []
    part_offsets: list[int] = []
    has_part = False
    for ch in group_chars:
        ruby = getattr(ch, "ruby", None)
        if ruby is None:
            continue
        timestamps = _offset_timestamps(getattr(ch, "timestamps", []) or [], offset_ms)
        for part_index, part in enumerate(list(getattr(ruby, "parts", []) or [])):
            part_text = str(getattr(part, "text", ""))
            for pause_text in ruby_pause_texts:
                part_text = part_text.replace(pause_text, "")
            if part_index < len(timestamps):
                timestamp = max(0, timestamps[part_index] - start_ms)
                if has_part:
                    reading_parts.append("".join(current_part))
                    current_part = []
                    part_offsets.append(timestamp)
            current_part.append(part_text)
            has_part = True
    if has_part:
        reading_parts.append("".join(current_part))
    return reading_parts, part_offsets


def _sentence_in_axis(
    sentence_singer_id: object,
    chars: list[Any],
    axis_singer_ids: frozenset[str],
    default_singer_id: str | None,
    singer_by_id: dict[str, Any],
) -> bool:
    """行级去留，与 ``nicokara_exporter._sentence_has_singer`` 同口径。"""

    sentence_effective = _normalized_axis_singer_id(
        sentence_singer_id, default_singer_id, singer_by_id
    )
    if sentence_effective in axis_singer_ids:
        return True
    for ch in chars:
        if (
            _axis_char_singer_id(
                ch, sentence_singer_id, default_singer_id, singer_by_id
            )
            in axis_singer_ids
        ):
            return True
    return False


def _normalized_axis_singer_id(
    value: object,
    default_singer_id: str | None,
    singer_by_id: dict[str, Any],
) -> str | None:
    """过滤口径的歌手归一化，对齐 ``nicokara_exporter._normalize_singer_id``。

    空 / ``?`` / ``未知`` / 不在歌手表中的 id 都归到默认歌手；与标签路径
    的 :func:`_effective_singer_id` 不同——那条路径保留原始 id 供 UI 显示。
    """

    text = str(value or "").strip()
    if not text or text in {"?", "未知"}:
        return default_singer_id
    if text not in singer_by_id:
        return default_singer_id
    return text


def _axis_char_singer_id(
    ch: Any,
    sentence_singer_id: object,
    default_singer_id: str | None,
    singer_by_id: dict[str, Any],
) -> str | None:
    effective = getattr(ch, "singer_id", "") or sentence_singer_id
    return _normalized_axis_singer_id(
        effective, default_singer_id, singer_by_id
    )


def _ruby_pause_texts() -> tuple[str, ...]:
    pause_char = get_ruby_pause_char()
    values = pause_char_variants(pause_char) | {RUBY_PAUSE_SENTINEL}
    return tuple(sorted((value for value in values if value), key=len, reverse=True))


def _group_end_ms(
    chars: list[Any], end: int, offset_ms: int, project: Any, sentence_index: int
) -> int | None:
    if end > 0:
        last = chars[end - 1]
        if bool(getattr(last, "is_sentence_end", False)):
            sentence_end = _offset_optional(getattr(last, "sentence_end_ts", None), offset_ms)
            if sentence_end is not None:
                return sentence_end
    for ch in chars[end:]:
        timestamp = _first_timestamp(ch, offset_ms)
        if timestamp is not None:
            return timestamp
        if bool(getattr(ch, "is_sentence_end", False)):
            sentence_end = _offset_optional(
                getattr(ch, "sentence_end_ts", None), offset_ms
            )
            if sentence_end is not None:
                return sentence_end
    for sentence in list(getattr(project, "sentences", []) or [])[sentence_index + 1 :]:
        sentence_chars = list(getattr(sentence, "characters", []) or [])
        for ch in sentence_chars:
            timestamp = _first_timestamp(ch, offset_ms)
            if timestamp is not None:
                return timestamp
    return None


def _previous_sentence_boundary_ms(
    project: Any, sentence_index: int, offset_ms: int
) -> int | None:
    """Return the closest usable boundary before a sentence's first anchor."""

    sentences = list(getattr(project, "sentences", []) or [])
    for sentence in reversed(sentences[:sentence_index]):
        sentence_chars = list(getattr(sentence, "characters", []) or [])
        for ch in reversed(sentence_chars):
            sentence_end = _offset_optional(
                getattr(ch, "sentence_end_ts", None), offset_ms
            )
            if sentence_end is not None:
                return sentence_end
            timestamps = _offset_timestamps(
                getattr(ch, "timestamps", []) or [], offset_ms
            )
            if timestamps:
                return timestamps[-1]
    return None


def _nearest_previous_timestamp(
    chars: list[Any], start: int, offset_ms: int
) -> int | None:
    for ch in reversed(chars[:start]):
        sentence_end = _offset_optional(getattr(ch, "sentence_end_ts", None), offset_ms)
        if sentence_end is not None:
            return sentence_end
        timestamps = _offset_timestamps(getattr(ch, "timestamps", []) or [], offset_ms)
        if timestamps:
            return timestamps[-1]
    return None


def _default_singer_id(singers: list[Any]) -> str | None:
    for singer in singers:
        if bool(getattr(singer, "is_default", False)):
            return str(getattr(singer, "id"))
    if singers:
        return str(getattr(singers[0], "id"))
    return None


def _effective_singer_id(value: object, default_singer_id: str | None) -> str | None:
    text = str(value or "").strip()
    if text and text not in {"?", "未知"}:
        return text
    return default_singer_id


def _singer_name(singer: Any | None) -> str | None:
    if singer is None:
        return None
    name = str(getattr(singer, "name", "") or "").strip()
    if bool(getattr(singer, "is_default", False)) and (
        bool(getattr(singer, "is_placeholder", False))
        or name in _DEFAULT_PLACEHOLDER_SINGER_NAMES
    ):
        return None
    return name or None


def _first_timestamp(ch: Any, offset_ms: int) -> int | None:
    timestamps = _offset_timestamps(getattr(ch, "timestamps", []) or [], offset_ms)
    return timestamps[0] if timestamps else None


def _offset_timestamps(values: list[Any], offset_ms: int) -> list[int]:
    return [max(0, int(value) + offset_ms) for value in values]


def _offset_optional(value: Any, offset_ms: int) -> int | None:
    if value is None:
        return None
    return max(0, int(value) + offset_ms)


def _spread_text_starts(
    start_ms: int,
    next_ts_ms: int | None,
    char_count: int,
) -> list[int]:
    if char_count <= 0:
        return []
    if char_count == 1 or next_ts_ms is None or next_ts_ms <= start_ms:
        return [start_ms] * char_count
    duration = next_ts_ms - start_ms
    return [start_ms + (duration * index) // char_count for index in range(char_count)]


def _is_blank_sentence(chars: list[Any]) -> bool:
    if not chars:
        return True
    return all(
        not str(getattr(ch, "char", "")).strip()
        and not (getattr(ch, "timestamps", []) or [])
        and getattr(ch, "sentence_end_ts", None) is None
        for ch in chars
    )


def _optional_text(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None
