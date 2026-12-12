"""Nicokara 逐字 LRC 解析器。

输入：SUG ``NicokaraExporter`` 产物（``.lrc``，UTF-8-BOM + CRLF + 含 ``@Ruby`` /
``@Offset`` / ``@Title`` 等元数据），输出 :class:`TimingTrack` 中间表示。

本模块照 ``nicokara_exporter.py`` 的格式规范实现，并对齐 NicoKaraMaker3 的 LRC
时间补全语义（尤其"绝不丢字"：行首/连读等无独立时间戳的字符必须保留）。
``[start]多字[next]`` 按非空白 Unicode 文本元素的数量等分；显式定时空格保留完整
区间，块内无独立时间的空格不消耗走字时间。这里直接产出最终字符起点，不把 LRC
共享块交给 Painter 按字体宽度二次分配；SUG ``.sug`` 直读仍保留原有宽度加权语义。
规范要点（详见导出器源码）：

- 时间戳 ``[MM:SS:CC]`` 厘秒精度
- 每个字符前有一个起始时间戳；行末附加结束时间戳
- 行内"呼吸/演唱停顿"在字符后立即追加一个释放时间戳（产生 ``[ts前]字[ts后][ts下一]`` 形式）
- 演唱者切换通过 ``【演唱者名】`` 标签标注
- 文件尾部依次为：空行 + ``@Title=...`` / ``@Artist=...`` / ``@Album=...``
  / ``@TaggingBy=...`` / ``@SilencemSec=...`` / 用户自定义行 / ``@Offset=±N``
  / ``@HeadOffset=±N``（加载时烘焙进行首共享时间戳，见 :func:`apply_head_offset`）
  / ``@RubyN=漢字,読み[t]...,pos1,pos2``
- 文件编码 UTF-8-BOM、CRLF 行尾、末尾换行
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import logging
import re
import unicodedata
from pathlib import Path
from typing import Collection, Iterable, Optional, Tuple

from krok_helper.subtitle_render.domain.timing import (
    GuideSymbol,
    RubyAnnotation,
    TimingChar,
    TimingLine,
    TimingTrack,
    TimingTrackMeta,
    apply_head_offset,
    normalize_combining_chars_in_lines,
    normalize_reversed_wipe_lines,
    normalize_ruby_annotation_text,
)
from krok_helper.subtitle_render.engine.timing.timeline import compute_char_intervals
from krok_helper.subtitle_render.sources.emoji_options import parse_emoji_margin

# 时间戳：``[MM:SS:CC]``（冒号厘秒，nicokara）/ ``[MM:SS.CC]``（点号厘秒，标准 LRC）/
# ``[MM:SS.mmm]``（点号毫秒，3 位）。秒与子秒间允许 ``:`` 或 ``.``；子秒 2 位=厘秒、3 位=毫秒。
# 对齐 submodule ``NicokaraParser.FLEXIBLE_TS_PATTERN``——旧实现只认冒号厘秒，导致点号
# 格式文件整篇匹配不到时间戳、正文被整体丢弃（漏字主因）。
_TS_RE = re.compile(r"\[(\d+):(\d+)[:.](\d{2,3})\]")
_SINGER_LABEL_RE = re.compile(r"【([^】]+)】")
_EMOJI_TAG_RE = re.compile(r"^@Emoji\d*=(.*)$", re.IGNORECASE)
# 元数据行：任意 ``@<key>=``（@Title/@Artist/@Album/@TaggingBy/@SilencemSec/
# @Offset/@RubyN/@Emoji/未知）都可出现在头部标签块或尾部。旧实现只认固定几个标签，导致 @Emoji
# 等行被当成正文（幻影空行 + 丢失歌手定义）。正文行总以 ``【…】`` 或 ``[ts]`` 开头，
# 不以 ``@`` 开头，故按 ``@key=`` 判定边界是安全的。
_META_PATTERN = re.compile(r"^\s*@\w+\s*=", re.IGNORECASE)


@dataclass(frozen=True)
class _ParsedRubyEntry:
    """An ``@RubyN`` entry plus its optional RL occurrence filter.

    RhythmicaLyrics uses the trailing positions to select occurrences, not as
    the ruby wipe interval.  Either edge may be omitted and both edges are
    inclusive.  Keeping ``None`` here is essential: collapsing a start-only
    range to ``[start, start]`` drops the exact boundary occurrence.
    """

    ruby: RubyAnnotation
    position_start_ms: Optional[int]
    position_end_ms: Optional[int]


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------


def load_nicokara_lrc(
    path: str | Path, *, keep_singer_label_text: bool = False
) -> TimingTrack:
    """从磁盘读取 Nicokara LRC 文件并解析。

    ``【演唱者名】`` 标签始终被识别为角色切换；没有 ``@Emoji`` 触发的标签
    按可见文本保留在歌词里。``keep_singer_label_text`` 开启后，带 ``@Emoji``
    触发的标签也保留文本（不再替换为头像）。
    """
    p = Path(path)
    raw = p.read_bytes()
    text = _decode_with_bom(raw)
    return timing_track_from_nicokara_text(
        text, base_dir=p.parent, keep_singer_label_text=keep_singer_label_text
    )


def timing_track_from_nicokara_text(
    text: str, *, base_dir: Path, keep_singer_label_text: bool = False
) -> TimingTrack:
    """Build a complete source track from already decoded Nicokara text."""
    track = parse_nicokara_lrc(text, keep_singer_label_text=keep_singer_label_text)
    body_lines, _tail_lines = _split_body_tail(_normalized_lines(text))
    _apply_emoji_guides(
        track, base_dir, body_lines, keep_singer_label_text=keep_singer_label_text
    )
    # 手工编辑的 LRC 理论上可含整行逆序；入口统一理顺 + 打标记。
    normalize_reversed_wipe_lines(track)
    # @HeadOffset 在逆序理顺之后烘焙，逆序行镜像出的「行首字」才是正确目标。
    apply_head_offset(track)
    return track


def parse_nicokara_lrc(
    text: str, *, keep_singer_label_text: bool = False
) -> TimingTrack:
    """解析 Nicokara LRC 文本为 :class:`TimingTrack`。

    本函数假定输入已经是 ``str``（已去 BOM）。``load_nicokara_lrc`` 会负责 IO + 解码。
    """
    body_lines, tail_lines = _split_body_tail(_normalized_lines(text))

    timing_lines = _parse_body_lines(
        body_lines,
        keep_singer_label_text=keep_singer_label_text,
        emoji_triggers=_emoji_trigger_labels(tail_lines),
    )
    # 组合浊点（テ+゙ 等）并入基字再解析注音：目标下标按合并后的单元格计算，
    # 注音基字文本已在 _parse_ruby_entry 内做同款 NFC，两侧书写形式一致。
    normalize_combining_chars_in_lines(timing_lines)
    meta, ruby_entries = _parse_tail(tail_lines)
    rubies = _resolve_positioned_rubies(timing_lines, ruby_entries)
    _backfill_leader_checkpoint_ms(timing_lines, rubies)
    # LRC 本身不保存分页和段落边界。这里只恢复歌词、空行和计时语义，
    # 进入字幕项目后再由该字幕源的加载设置统一生成 page_plan。
    return TimingTrack(meta=meta, lines=timing_lines, rubies=rubies)


# ---------------------------------------------------------------------------
# 内部：编码 / 文本预处理
# ---------------------------------------------------------------------------


def _decode_with_bom(raw: bytes) -> str:
    # 兼容 UTF-8 with/without BOM；其他编码不在 Nicokara 规范内
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8")
    return raw.decode("utf-8")


def _strip_bom(text: str) -> str:
    if text.startswith("﻿"):
        return text[1:]
    return text


def _normalized_lines(text: str) -> list[str]:
    text = _strip_bom(text)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # 末尾空行（来自 trailing newline）丢掉，避免误判尾部
    if lines and lines[-1] == "":
        lines.pop()
    return lines


# ---------------------------------------------------------------------------
# 内部：body / tail 切分
# ---------------------------------------------------------------------------


def _split_body_tail(lines: list[str]) -> Tuple[list[str], list[str]]:
    """切分正文与元数据，同时接受文件头的元数据块。

    RhythmicaLyrics 的 KRA 可以把 @Artist/@Title/@Offset 放在正文前。
    移出头部标签后，仍按第一条尾部标签划分正文，保留自定义尾部行。
    """
    header: list[str] = []
    start = 0
    while start < len(lines):
        line = lines[start]
        if _META_PATTERN.match(line):
            header.append(line)
        elif line.strip():
            break
        start += 1
    if header and any(
        _TS_RE.search(line) for line in lines[start:] if not _META_PATTERN.match(line)
    ):
        lines = lines[start:]
    else:
        header = []
    first_meta = next(
        (i for i, ln in enumerate(lines) if _META_PATTERN.match(ln)),
        None,
    )
    if first_meta is None:
        return list(lines), header
    boundary = first_meta
    while boundary > 0 and lines[boundary - 1].strip() == "":
        boundary -= 1
    return lines[:boundary], header + lines[boundary:]


def _emoji_trigger_labels(lines: Iterable[str]) -> frozenset[str]:
    """从尾部元数据行提取全部 ``@Emoji`` 触发字符串（含 ``【…】`` 与裸文本形式）。"""
    triggers: set[str] = set()
    for line in lines:
        match = _EMOJI_TAG_RE.match(str(line).strip())
        if match is None:
            continue
        parts = [part.strip() for part in match.group(1).replace("，", ",").split(",")]
        if len(parts) >= 2 and parts[0] and parts[1]:
            triggers.add(parts[0])
    return frozenset(triggers)


def _kept_singer_tag_text(
    label: str, *, keep: bool, emoji_triggers: Collection[str]
) -> Optional[str]:
    """返回应按可见文本保留的 ``【…】`` 标签原文（角色切换始终照常生效）。

    没有 ``@Emoji`` 触发的标签无条件保留（无论开关）；有触发的标签默认
    走头像替换路径不保留，仅当 ``keep``（保留歌词中【xxx】演唱者名）开启
    时也保留文本。
    """
    tag = f"【{label}】"
    if tag in emoji_triggers or label in emoji_triggers:
        return tag if keep else None
    return tag


def _apply_emoji_guides(
    track: TimingTrack,
    base_dir: Path,
    body_lines: list[str],
    *,
    keep_singer_label_text: bool = False,
) -> None:
    """把 ``@Emoji`` 触发标签应用到每行（SHINTA NicokaraMaker3 规格）。

    触发字符串在正文里出现一次就原位替换一次为图片，没有"角色名"特判，
    也不占用 ``guide_symbol`` 行前槽位（SUG 分色标签设置助手的透明 1x1
    占位 + 负 MarginRight 隐形分色即依赖这一语义）。被替换的标签已由正文
    解析剥成角色，``line.chars`` 里没有对应字符，因此必须插入合成字符承载
    头像。整行只有 ``[ts]【朵】`` 这种独立标签（间奏喊话 / 应援）时正文解
    析不产出任何字符，这里同样插入合成头像字符，起点取标签自带的时间戳。
    ``keep_singer_label_text`` 开启时 ``【…】`` 标签一律保留文本，不再插入
    头像；可见字符触发（如 ``@Emoji=♪``）不受该开关影响，仍原位替换。
    """
    specs = _parse_emoji_specs(track.meta.custom, base_dir)
    if not specs:
        return
    specs_by_trigger = {str(spec["trigger"]): spec for spec in specs}
    for row, (line, raw_line) in enumerate(zip(track.lines, body_lines)):
        if line.is_blank:
            continue
        raw_text = str(raw_line)
        matched = [trigger for trigger in specs_by_trigger if trigger and trigger in raw_text]
        if not matched:
            continue
        # 可见字符触发（如 ``@Emoji=♪``）：替换该字符本身（每个出现都替换），
        # 打轴时间不变。
        for trigger in matched:
            for inline_index in _line_text_indices(line, trigger):
                line.inline_guide_symbols[inline_index] = _emoji_guide_symbol(
                    specs_by_trigger[trigger], anchored=False
                )
        _insert_inline_emoji_tags(
            track,
            row,
            line,
            raw_text,
            specs_by_trigger,
            keep_singer_label_text=keep_singer_label_text,
        )


def _insert_inline_emoji_tags(
    track: TimingTrack,
    row: int,
    line: TimingLine,
    raw_text: str,
    specs_by_trigger: dict[str, dict[str, object]],
    *,
    keep_singer_label_text: bool = False,
) -> None:
    """在行内每个标签触发位置插入头像字符。

    头像起点优先取后继字符的 ``start_ms``（SUG 导出器把标签写在后继字符
    时间戳之前，即 ``【B】[ts]い``；手工编辑的 ``[ts]【B】い`` 同样支持）；
    无后继字符时取标签自带的 ``[ts]``
    （``[ts]【朵】`` 这种间奏喊话行——标签是本时间戳的唯一内容）；
    都没有才退回 ``line.end_ms``。这样原有字符的走字区间一个都不变，
    独立标签行也能拿到自己的窗口做头像 wipe。
    """
    offset = 0
    for trigger, raw_index, own_ts in _emoji_tag_occurrences(
        raw_text,
        set(specs_by_trigger),
        keep_singer_label_text=keep_singer_label_text,
    ):
        index = raw_index + offset
        following = line.chars[index] if index < len(line.chars) else None
        if following is not None:
            start_ms = following.start_ms
        elif own_ts is not None:
            start_ms = own_ts
        elif line.end_ms is not None:
            start_ms = line.end_ms
        else:
            # 无任何时间锚点（无时间戳的纯标签行）：无法定位，跳过该次插入。
            continue
        line.inline_guide_symbols = {
            (key + 1 if key >= index else key): symbol
            for key, symbol in line.inline_guide_symbols.items()
        }
        line.chars.insert(
            index,
            TimingChar(text=trigger, start_ms=start_ms, role_label=trigger[1:-1]),
        )
        line.inline_guide_symbols[index] = _emoji_guide_symbol(
            specs_by_trigger[trigger], anchored=False
        )
        _shift_ruby_char_targets(track, row, index)
        offset += 1


def _emoji_tag_occurrences(
    raw_line: str,
    triggers: set[str],
    *,
    keep_singer_label_text: bool = False,
) -> list[tuple[str, int, Optional[int]]]:
    """按出现顺序列出命中 emoji 触发的 ``【…】`` 标签、插入下标与自带时间戳。

    插入下标 = 标签之前已产出的可见字符数。这里复用正文解析同一套
    token / 角色切分 / 文本元素计数逻辑，保证与 ``line.chars`` 严格对齐。

    自带时间戳 = 标签是其文本 token 首个元素时，紧邻该 token 之前的
    ``[ts]``——即 ``[ts]【朵】`` 里直接属于该标签的时间戳。标签前面还有
    其他文字（``あ【B】``）时该标签没有独立时间戳，返回 ``None``。
    """
    occurrences: list[tuple[str, int, Optional[int]]] = []
    char_index = 0
    pending_ts: Optional[int] = None
    for token_type, token_value in _tokenize_line(raw_line):
        if token_type == "ts":
            pending_ts = int(token_value)  # type: ignore[arg-type]
            continue
        # ``_tokenize_line`` 里 ts / text 严格交替：紧邻本文本 token 之前的
        # ``[ts]`` 就是它的前导时间戳；行首直接以文字开头时为 None。
        token_ts = pending_ts
        pending_ts = None
        token_first_element = True
        for kind, value in _split_role_labels(str(token_value)):
            if kind == "role":
                tag = f"【{value}】"
                if tag in triggers and not keep_singer_label_text:
                    occurrences.append(
                        (tag, char_index, token_ts if token_first_element else None)
                    )
                elif _kept_singer_tag_text(
                    value, keep=keep_singer_label_text, emoji_triggers=triggers
                ):
                    # 该标签在正文解析里已按可见文本保留（无 @Emoji 触发，
                    # 或开启了「保留歌词中【xxx】演唱者名」），这里同样计数，
                    # 保证其余头像的插入下标与 ``line.chars`` 对齐。
                    char_index += len(_text_elements(tag))
                token_first_element = False
                continue
            token_first_element = False
            char_index += len(_text_elements(value))
    return occurrences


def _shift_ruby_char_targets(track: TimingTrack, row: int, index: int) -> None:
    """行内插入头像字符后，平移该行注音的 ``target_char_*`` 半开区间。"""
    for ruby in track.rubies:
        if ruby.target_line_index != row:
            continue
        if ruby.target_char_start is None or ruby.target_char_end is None:
            continue
        if index <= ruby.target_char_start:
            ruby.target_char_start += 1
            ruby.target_char_end += 1
        elif index < ruby.target_char_end:
            ruby.target_char_end += 1


def _parse_emoji_specs(lines: Iterable[str], base_dir: Path) -> list[dict[str, object]]:
    specs: list[dict[str, object]] = []
    seen: set[str] = set()
    for line in lines:
        match = _EMOJI_TAG_RE.match(str(line).strip())
        if match is None:
            continue
        parts = [part.strip() for part in match.group(1).replace("，", ",").split(",")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            continue
        trigger = parts[0]
        if trigger in seen:
            continue
        seen.add(trigger)
        before = _resolve_emoji_image(parts[1], base_dir)
        after = _resolve_emoji_image(parts[2], base_dir) if len(parts) >= 3 and parts[2] else None
        if not before.is_file():
            # 图片缺失不阻塞加载（布局回退占位宽度），但必须留痕——否则画面
            # 上头像悄悄消失，用户无从排查（分色占位图忘放进目录是常见场景）。
            logging.getLogger(__name__).warning(
                "@Emoji 图片不存在（该触发字符将不显示头像）：%s", before
            )
        if after is not None and not after.is_file():
            logging.getLogger(__name__).warning(
                "@Emoji 擦除后图片不存在：%s", after
            )
        spec: dict[str, object] = {
            "trigger": trigger,
            "before": str(before),
            "after": str(after) if after is not None else None,
            "zoom": 100,
            "fix": False,
            "no_decor": False,
            "force_wipe_decor": False,
            "margin_left": 0,
            "margin_right": 0,
            "margin_bottom": 0,
        }
        for raw_option in parts[3:]:
            option = raw_option.strip()
            if not option:
                continue
            key, sep, raw_value = option.partition("=")
            key_lower = key.strip().lower()
            value = raw_value.strip().rstrip("%")
            if sep and key_lower == "zoom":
                spec["zoom"] = max(_parse_int(value, int(spec["zoom"])), 1)
            elif key_lower == "fix":
                spec["fix"] = True
            elif key_lower == "nodecor":
                spec["no_decor"] = True
            elif key_lower == "forcewipedecor":
                spec["force_wipe_decor"] = True
            elif sep and key_lower == "marginleft":
                spec["margin_left"] = parse_emoji_margin(value, int(spec["margin_left"]))
            elif sep and key_lower == "marginright":
                spec["margin_right"] = parse_emoji_margin(value, int(spec["margin_right"]))
            elif sep and key_lower == "marginbottom":
                spec["margin_bottom"] = parse_emoji_margin(value, int(spec["margin_bottom"]))
        specs.append(spec)
    return specs


def _resolve_emoji_image(path_text: str, base_dir: Path) -> Path:
    path = Path(path_text)
    return path if path.is_absolute() else base_dir / path


def _emoji_guide_symbol(spec: dict[str, object], *, anchored: bool) -> GuideSymbol:
    trigger = str(spec.get("trigger") or "")
    return GuideSymbol(
        name=f"N3 Emoji {trigger}",
        kind="bitmap",
        bitmap_before_path=str(spec.get("before") or ""),
        bitmap_after_path=str(spec.get("after") or "") or None,
        bitmap_zoom_percent=max(int(spec.get("zoom") or 100), 1),
        bitmap_fix_size=bool(spec.get("fix")),
        bitmap_no_decor=bool(spec.get("no_decor")),
        bitmap_force_wipe_decor=bool(spec.get("force_wipe_decor")),
        bitmap_margin_left_px=int(spec.get("margin_left") or 0),
        bitmap_margin_right_px=int(spec.get("margin_right") or 0),
        bitmap_margin_bottom_px=int(spec.get("margin_bottom") or 0),
        prefix_timing="anchored" if anchored else "pre_roll",
    )


def _line_text_indices(line: TimingLine, trigger: str) -> list[int]:
    """行内所有与触发串完整对齐的字符下标（原位替换用）。

    与正文解析同一套「字符文本 == 触发串」对齐口径：单字触发（``♪`` /
    ``朵`` / 单个文本元素）每个出现都返回；跨多字符的触发串若从未与
    单个字符对齐则不匹配，维持历史行为。
    """
    if not trigger:
        return []
    return [index for index, char in enumerate(line.chars) if char.text == trigger]


# ---------------------------------------------------------------------------
# 内部：body 行解析
# ---------------------------------------------------------------------------


def _ts_to_ms(minutes: str, seconds: str, sub: str) -> int:
    # 子秒 2 位=厘秒（×10→ms），3 位=毫秒（原样）。与 submodule _parse_nicokara_timestamp 一致。
    millis = int(sub) * 10 if len(sub) == 2 else int(sub)
    return (int(minutes) * 60 + int(seconds)) * 1000 + millis


def _tokenize_line(line: str) -> list[tuple[str, object]]:
    """把行切成 ``('ts', ms)`` / ``('text', str)`` 交替序列。"""
    tokens: list[tuple[str, object]] = []
    pos = 0
    n = len(line)
    while pos < n:
        m = _TS_RE.match(line, pos)
        if m:
            tokens.append(("ts", _ts_to_ms(*m.groups())))
            pos = m.end()
            continue
        nxt = _TS_RE.search(line, pos)
        end = nxt.start() if nxt else n
        text = line[pos:end]
        if text:
            tokens.append(("text", text))
        pos = end
    return tokens


def _parse_body_lines(
    lines: Iterable[str],
    *,
    keep_singer_label_text: bool = False,
    emoji_triggers: Collection[str] = frozenset(),
) -> list[TimingLine]:
    timing_lines: list[TimingLine] = []
    current_singer_label: Optional[str] = None
    singer_ids: dict[str, int] = {}
    # 「角色 / 配色」标签跨行延续：上一行末尾生效的标签继续作用到下一行，直到下次切换。
    active_role: Optional[str] = None

    for raw_line in lines:
        line, active_role = _parse_body_line(
            raw_line,
            active_role,
            keep_singer_label_text=keep_singer_label_text,
            emoji_triggers=emoji_triggers,
        )
        if line.singer_label is not None:
            current_singer_label = line.singer_label
        elif line.chars and current_singer_label is not None:
            line.singer_label = current_singer_label

        if line.singer_label is not None:
            if line.singer_label not in singer_ids:
                singer_ids[line.singer_label] = len(singer_ids)
            line.singer_id = singer_ids[line.singer_label]
        # Ruby annotations resolve their owning line by this index; see
        # TimingLine.track_line_index.
        line.track_line_index = len(timing_lines)
        timing_lines.append(line)
    _normalize_cross_line_anchors(timing_lines)
    return timing_lines


def _parse_body_line(
    line: str,
    active_role: Optional[str] = None,
    *,
    keep_singer_label_text: bool = False,
    emoji_triggers: Collection[str] = frozenset(),
) -> tuple[TimingLine, Optional[str]]:
    """解析一条 body 行。返回 ``(TimingLine, 行末生效的角色标签)``。

    支持 ``[ts]字[ts]字...[ts_end]``、行首/行中 ``【N配色】`` 角色标签、行内停顿释放。
    ``【...】`` 在一行内可多次出现，每次切换其后字符的 ``role_label``；``active_role``
    由调用方跨行透传（标签会延续到下一次切换）。完全没有时间戳和字符的行视为
    ``is_blank``。``line.singer_label`` 仍记该行第一个标签（向后兼容现有歌手机制）。
    """
    tokens = _tokenize_line(line)

    chars: list[TimingChar] = []
    singer_label: Optional[str] = None
    pending_ts: Optional[int] = None
    # 行首（第一个 [ts] 之前）的可见字符缓存：连读字 / 行首空格等无独立起始时间戳的
    # 字符，nicokara 规范里是"与后一字共享时间"，不能丢（旧实现直接忽略 → 正文漏字）。
    leading_buffer: list[tuple[str, Optional[str]]] = []

    for token_index, (ttype, tval) in enumerate(tokens):
        if ttype == "ts":
            ts = int(tval)  # type: ignore[arg-type]
            if pending_ts is not None and chars:
                # 两个连续 [ts] 且前面已有字符 → 前一个 [ts] 是上一字的释放点
                chars[-1].pause_release_ms = pending_ts
                chars[-1].explicit_end = True
            pending_ts = ts
            continue
        # text token
        text = str(tval)
        parts = _split_role_labels(text)
        if not parts:
            continue
        if all(kind == "role" for kind, _value in parts):
            for _kind, label in parts:
                active_role = label
                if singer_label is None:
                    singer_label = active_role
                kept = _kept_singer_tag_text(
                    label,
                    keep=keep_singer_label_text,
                    emoji_triggers=emoji_triggers,
                )
                if kept is None:
                    continue
                if pending_ts is not None:
                    # 独立标签行（``[ts]【朵】`` 间奏喊话）：标签文本以自带
                    # 时间戳为起点 / 终点成为可见字符。
                    for ch in _text_elements(kept):
                        chars.append(
                            TimingChar(text=ch, start_ms=pending_ts, role_label=active_role)
                        )
                else:
                    # 标签在第一个 [ts] 之前：与行首无时间戳字符同样先缓存，
                    # 等首个时间戳到来时补回（``【B】[ts]う``）。
                    for ch in _text_elements(kept):
                        leading_buffer.append((ch, active_role))
            continue
        # 普通字符：使用前面 pending 的 [ts] 作为起点
        if pending_ts is None:
            # text 在第一个 [ts] 之前：角色标签照常生效；可见字符**先缓存**（连读 / 行首
            # 空格等无独立时间戳的字符），等第一个时间戳到来时以该 ts 作为起点补回，
            # 不再直接丢弃（修复正文行首漏字，对齐 submodule NicokaraParser 的"绝不丢字"）。
            for kind, value in parts:
                if kind == "role":
                    active_role = value
                    if singer_label is None:
                        singer_label = active_role
                    kept = _kept_singer_tag_text(
                        value,
                        keep=keep_singer_label_text,
                        emoji_triggers=emoji_triggers,
                    )
                    if kept is not None:
                        for ch in _text_elements(kept):
                            leading_buffer.append((ch, active_role))
                    continue
                for ch in _text_elements(value):
                    leading_buffer.append((ch, active_role))
            continue
        next_ts = _next_token_ts(tokens, token_index)
        text_entries: list[tuple[str, Optional[str]]] = []
        role_for_entry = active_role
        for kind, value in parts:
            if kind == "role":
                role_for_entry = value
                kept = _kept_singer_tag_text(
                    value,
                    keep=keep_singer_label_text,
                    emoji_triggers=emoji_triggers,
                )
                if kept is not None:
                    text_entries.extend(
                        (element, role_for_entry) for element in _text_elements(kept)
                    )
                continue
            text_entries.extend((element, role_for_entry) for element in _text_elements(value))
        if next_ts is None:
            # SUG 导出 nicokara .lrc 时会丢弃行末无时间戳的空白字符；解析侧对称
            # 过滤，避免行尾空格分走字锚点（source_span_count）并参与行宽/页布局。
            # 组内第一个字符承载本组 [ts] 锚点（含"仅一个空格"的组），保留。
            while len(text_entries) > 1 and _blank_after_variation_strip(
                text_entries[-1][0]
            ):
                text_entries.pop()
        visible_count = len(text_entries)
        if visible_count <= 0:
            for kind, value in parts:
                if kind != "role":
                    continue
                active_role = value
                if singer_label is None:
                    singer_label = active_role
            continue
        # 行首缓存字符补回：以本组的起点 ts 作为它们的起始（与本组首字共享时间）。
        if leading_buffer:
            for ch, role in leading_buffer:
                chars.append(
                    TimingChar(
                        text=ch,
                        start_ms=pending_ts,
                        role_label=role,
                    )
                )
            leading_buffer.clear()
        char_starts = _spread_text_starts(
            pending_ts,
            next_ts,
            [element for element, _role in text_entries],
        )
        unresolved_tail = visible_count > 1 and next_ts is None
        for start_index, (ch, ch_role) in enumerate(text_entries):
            chars.append(
                TimingChar(
                    text=ch,
                    start_ms=char_starts[start_index],
                    explicit_start=start_index == 0,
                    explicit_end=(
                        start_index == visible_count - 1 and next_ts is not None
                    ),
                    role_label=ch_role,
                    # Temporary parser marker. Cross-line completion uses
                    # the following line start, then clears these fields so
                    # Painter cannot apply SUG's width-weighted span logic.
                    source_span_start_ms=pending_ts if unresolved_tail else None,
                    source_span_end_ms=None,
                    source_span_index=start_index if unresolved_tail else 0,
                    source_span_count=visible_count if unresolved_tail else 1,
                )
            )
        # parts 里最后一个角色标签继续对后续 token 生效。
        active_role = role_for_entry
        pending_ts = None

    # tokens 用完后仍剩 pending_ts → 是行末结束时间戳
    end_ms = pending_ts
    if end_ms is not None and chars:
        chars[-1].explicit_end = True

    # 行内有时间戳、但行首缓存字符一直没机会补回（如 ` [ts]` 仅"行首文本 + 结束 ts"）：
    # 用行末 ts 作为起点补回，仍不丢字。完全无时间戳的纯文本行保持空行语义（丢弃缓存）。
    if leading_buffer and end_ms is not None:
        while leading_buffer and _blank_after_variation_strip(leading_buffer[-1][0]):
            leading_buffer.pop()
        for ch, role in leading_buffer:
            chars.append(
                TimingChar(
                    text=ch,
                    start_ms=end_ms,
                    role_label=role,
                )
            )
        leading_buffer.clear()

    raw = line.strip()
    is_blank = not chars and end_ms is None and singer_label is None and raw == ""

    return (
        TimingLine(
            chars=chars,
            end_ms=end_ms,
            singer_label=singer_label,
            is_blank=is_blank,
        ),
        active_role,
    )


def _normalize_cross_line_anchors(lines: list[TimingLine]) -> None:
    _borrow_missing_line_ends(lines)
    _normalize_trailing_unclosed_blocks(lines)


def _normalize_trailing_unclosed_blocks(lines: list[TimingLine]) -> None:
    """Spread a final multi-char block with no explicit line end to next line.

    N3 uses the next sentence's first timestamp as the final untimed group end.
    LRC export omits an explicit trailing timestamp for some lines (for example
    ``[01:04:48]love``), so apply the same count-based completion after the
    compatibility ``line.end_ms`` borrow runs.
    """

    for line in lines:
        if line.is_blank or not line.chars or line.end_ms is None:
            continue
        end_ms = line.end_ms
        chars = line.chars
        last = chars[-1]
        group_count = int(last.source_span_count)
        if (
            group_count <= 1
            or group_count > len(chars)
            or last.source_span_index != group_count - 1
            or last.source_span_end_ms is not None
        ):
            continue
        group_start = len(chars) - group_count
        group = chars[group_start:]
        start_ms = last.source_span_start_ms
        if start_ms is None or end_ms <= start_ms:
            for ch in group:
                _clear_source_span(ch)
            continue
        if any(
            ch.source_span_start_ms != start_ms
            or ch.source_span_end_ms is not None
            or ch.source_span_index != offset
            or ch.source_span_count != group_count
            for offset, ch in enumerate(group)
        ):
            continue
        starts = _spread_text_starts(
            start_ms,
            end_ms,
            [ch.text for ch in group],
        )
        for ch, resolved_start in zip(group, starts):
            ch.start_ms = resolved_start
            _clear_source_span(ch)


def _clear_source_span(ch: TimingChar) -> None:
    ch.source_span_start_ms = None
    ch.source_span_end_ms = None
    ch.source_span_index = 0
    ch.source_span_count = 1

def _borrow_missing_line_ends(lines: list[TimingLine]) -> None:
    for index, line in enumerate(lines):
        if line.is_blank or not line.chars or line.end_ms is not None:
            continue
        next_start = _next_line_leader_ms(lines, index + 1)
        if next_start is not None and next_start >= line.chars[-1].start_ms:
            line.end_ms = next_start
            continue
        # N3 的最后一行没有后继锚点时，把末字符结束补为最后一个有效起点，
        # 即未闭合尾组为零时长，而不是凭空延长到播放器末尾。
        line.end_ms = line.chars[-1].start_ms


def _next_line_leader_ms(lines: list[TimingLine], start_index: int) -> Optional[int]:
    for line in lines[start_index:]:
        if line.is_blank or not line.chars:
            continue
        return _line_leader_ms(line)
    return None


def _line_leader_ms(line: TimingLine) -> Optional[int]:
    if not line.chars:
        return None
    return line.chars[0].start_ms


def _split_role_labels(text: str) -> list[tuple[str, str]]:
    parts: list[tuple[str, str]] = []
    pos = 0
    for match in _SINGER_LABEL_RE.finditer(text):
        if match.start() > pos:
            parts.append(("text", text[pos:match.start()]))
        parts.append(("role", match.group(1)))
        pos = match.end()
    if pos < len(text):
        parts.append(("text", text[pos:]))
    return parts


def _next_token_ts(tokens: list[tuple[str, object]], token_index: int) -> Optional[int]:
    """Return the timestamp token immediately after a text token, if present."""
    next_index = token_index + 1
    if next_index >= len(tokens):
        return None
    next_type, next_value = tokens[next_index]
    if next_type != "ts":
        return None
    return int(next_value)  # type: ignore[arg-type]


def _spread_text_starts(
    start_ms: int,
    next_ts_ms: Optional[int],
    elements: list[str],
) -> list[int]:
    """Apply N3 ``ComplementTimes`` semantics to one timestamp-delimited block.

    Time is divided by the number of non-space text elements. Untimed spaces
    share the following boundary and consume no duration; a standalone timed
    space still retains the whole interval through the next character start.
    """
    if not elements:
        return []
    if next_ts_ms is None or next_ts_ms <= start_ms:
        return [start_ms] * len(elements)
    timed_count = sum(not element.isspace() for element in elements)
    if timed_count <= 0:
        return [start_ms] * len(elements)
    duration = next_ts_ms - start_ms
    completed = 0
    starts: list[int] = []
    for element in elements:
        starts.append(start_ms + (duration * completed) // timed_count)
        if not element.isspace():
            completed += 1
    return starts


def _blank_after_variation_strip(text: str) -> bool:
    """先剥变体选择符再判空白（对齐 SUG nicokara 导出的行末尾巴口径）。"""
    return not "".join(
        ch
        for ch in text
        if not (0xFE00 <= ord(ch) <= 0xFE0F or 0xE0100 <= ord(ch) <= 0xE01EF)
    ).strip()


def _text_elements(text: str) -> list[str]:
    """Split text like .NET ``StringInfo`` instead of iterating code points.

    N3 assigns time per Unicode text element. Python's standard library has no
    full grapheme-break iterator, but combining marks, variation selectors,
    emoji skin-tone modifiers and ZWJ sequences cover the forms used by LRC.
    """
    elements: list[str] = []
    join_next = False
    for char in text:
        codepoint = ord(char)
        combining = unicodedata.category(char) in {"Mn", "Mc", "Me"}
        variation = 0xFE00 <= codepoint <= 0xFE0F or 0xE0100 <= codepoint <= 0xE01EF
        emoji_modifier = 0x1F3FB <= codepoint <= 0x1F3FF
        if elements and (combining or variation or emoji_modifier or join_next or char == "\u200d"):
            elements[-1] += char
        else:
            elements.append(char)
        join_next = char == "\u200d"
    return elements


# ---------------------------------------------------------------------------
# 内部：tail 元数据 + @Ruby 解析
# ---------------------------------------------------------------------------


def _parse_tail(tail_lines: Iterable[str]) -> Tuple[TimingTrackMeta, list[_ParsedRubyEntry]]:
    meta = TimingTrackMeta()
    rubies: list[_ParsedRubyEntry] = []
    for raw in tail_lines:
        ln = raw.strip()
        if ln == "":
            continue
        # @RubyN=...
        m_ruby = re.match(r"^@Ruby(\d+)\s*=\s*(.*)$", ln, re.IGNORECASE)
        if m_ruby:
            entry = _parse_ruby_entry(m_ruby.group(2))
            if entry is not None:
                rubies.append(entry)
            continue
        # @Title= / @Artist= / @Album= / @TaggingBy= / @SilencemSec= / @Offset= / @HeadOffset=
        m_kv = re.match(r"^@([A-Za-z]+)\s*=\s*(.*)$", ln)
        if m_kv:
            key = m_kv.group(1).lower()
            val = m_kv.group(2).strip()
            if key == "title":
                meta.title = val
            elif key == "artist":
                meta.artist = val
            elif key == "album":
                meta.album = val
            elif key == "taggingby":
                meta.tagging_by = val
            elif key == "silencemsec":
                meta.silence_ms = _parse_int(val, 0)
            elif key == "offset":
                meta.offset_ms = _parse_signed_int(val, 0)
            elif key == "headoffset":
                meta.head_offset_ms = _parse_signed_int(val, 0)
            else:
                # 未知 @标签：原样进 custom 便于 round-trip
                meta.custom.append(ln)
            continue
        # 非 @ 行：用户自定义，原样保留
        meta.custom.append(ln)
    return meta, rubies


def _parse_int(value: str, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_signed_int(value: str, default: int) -> int:
    # @Offset / @HeadOffset 可能形如 "+1200" / "-300"
    v = value.strip()
    sign = 1
    if v.startswith("+"):
        v = v[1:]
    elif v.startswith("-"):
        sign = -1
        v = v[1:]
    n = _parse_int(v, default)
    return sign * n


def _parse_ruby_entry(payload: str) -> Optional[_ParsedRubyEntry]:
    """解析单条 ``@RubyN`` 的右值：``漢字,読み[t1][t2]...,pos1,pos2``。

    - ``pos1`` / ``pos2`` 是 ``[MM:SS:CC]`` 格式（含中括号）
    - ``読み`` 中可能内嵌 mora 级时间戳 ``[t]``
    - 漢字 / 読み 内一般不含逗号；按规范以逗号切分
    """
    parts = payload.split(",")
    if len(parts) < 2:
        return None
    kanji = parts[0]
    reading_raw = parts[1]
    pos1_raw = parts[2] if len(parts) >= 3 else ""
    pos2_raw = parts[3] if len(parts) >= 4 else ""

    # 读音内 mora 时间戳：去掉它们得到 reading，单独收集毫秒
    # SUG exports these timestamps relative to pos_start_ms, not the global
    # song timeline. Keep them relative; the painter adds pos_start_ms.
    reading_part_ms: list[int] = []
    reading_parts: list[str] = []
    cursor = 0
    for m in _TS_RE.finditer(reading_raw):
        reading_parts.append(reading_raw[cursor:m.start()])
        reading_part_ms.append(_ts_to_ms(*m.groups()))
        cursor = m.end()
    reading_parts.append(reading_raw[cursor:])
    reading = "".join(reading_parts)

    position_start_ms = _extract_first_ts(pos1_raw)
    position_end_ms = _extract_first_ts(pos2_raw)
    stored_start_ms = position_start_ms or 0
    stored_end_ms = position_end_ms if position_end_ms is not None else stored_start_ms

    ruby = RubyAnnotation(
        kanji=kanji,
        reading=reading,
        reading_part_ms=reading_part_ms,
        pos_start_ms=stored_start_ms,
        pos_end_ms=stored_end_ms,
        reading_parts=reading_parts,
    )
    # 基字与正文同一书写形式（分解浊点组合成 デ 等），位置驱动的文本匹配才对得上。
    normalize_ruby_annotation_text(ruby)
    return _ParsedRubyEntry(
        ruby=ruby,
        position_start_ms=position_start_ms,
        position_end_ms=position_end_ms,
    )


def _extract_first_ts(raw: str) -> Optional[int]:
    m = _TS_RE.search(raw)
    if not m:
        return None
    return _ts_to_ms(*m.groups())


# N3 ``LyricsRubyInfo`` 的 EndTime 缺省值（99:59:99）：等价于「没有上界」。
_RL_OPEN_END_MS = 5_999_990


def _resolve_positioned_rubies(
    lines: list[TimingLine], entries: list[_ParsedRubyEntry]
) -> list[RubyAnnotation]:
    """Assign the ``@RubyN`` entries position by position, the way N3 does.

    N3's ``LyricsInfosComplementer.ComplementRubies`` sorts entries by base-text
    length descending and then walks every lyrics line left to right.  At each
    character position it takes the longest entry whose base text is a prefix
    there and whose ``[BeginTime, EndTime]`` *contains* the base group's own
    span, records it, and jumps past the whole group.

    Three consequences matter, and none of them fall out of searching the line
    for each entry's text instead:

    * a shorter entry never competes with a longer one that matched, so ``呼吸``
      claims both characters and ``呼``'s own reading cannot also land there;
    * a character can only ever receive one annotation;
    * every repeat of one base text in a line gets its own annotation, which is
      what a line like ``ケロケロケロ…`` needs.

    Each resolved annotation carries the exact ``target_char_*`` range, so the
    renderers consume it directly rather than re-deriving it by text search.
    Entries that match nowhere are kept unchanged: the parser stays lossless for
    metadata round-trips, and they remain subject to the historical fallback.

    Exporters such as SUG write one identical entry per repeat (``C'mon`` four
    times in a line gives four equal ``@RubyN``).  N3's tie rule alone keeps
    picking the first of them, leaving the twins unmatched; their text-search
    fallback then stacked every twin on the first case-sensitive match and the
    upper-ruby push opened a large gap there.  So on an exact tie between
    identical entries a still-unused twin is taken, and a twin left over after
    that is dropped rather than drawn a second time.  Entries that differ in
    any field keep the N3 order unchanged.
    """

    # Longest base first; ``sorted`` is stable so equal lengths keep file order,
    # which is how N3's strict `<` score comparison breaks ties as well.
    ranked = sorted(
        enumerate(entries),
        key=lambda item: -len(item[1].ruby.kanji),
    )
    resolved: list[tuple[int, RubyAnnotation]] = []
    matched_orders: set[int] = set()

    for line_index, line in enumerate(lines):
        if not line.chars:
            continue
        intervals = compute_char_intervals(line)
        index = 0
        while index < len(line.chars):
            best: Optional[tuple[int, _ParsedRubyEntry, int, int, int]] = None
            for order, entry in ranked:
                ruby = entry.ruby
                if not ruby.kanji or not ruby.reading:
                    continue
                span = _base_char_span(line, index, ruby.kanji)
                if span is None:
                    continue
                group_start = intervals[index][0]
                group_end = intervals[index + span - 1][1]
                # 演唱段延伸：kanji 右侧紧随的无独立时间戳字符（如
                # ``{今||…い|ま}、`` 的顿号）与 leader 同属一个演唱段。SUG
                # exporter 写的 pos2 本就是段尾（下一锚点），把 group_end 压在
                # kanji 自己的区间尾会把注音窗口截短，末段假名失去走字时间。
                segment_end = index + span
                while (
                    segment_end < len(line.chars)
                    and not line.chars[segment_end].explicit_start
                ):
                    segment_end += 1
                if segment_end > index + span:
                    group_end = intervals[segment_end - 1][1]
                begin_bound = (
                    0 if entry.position_start_ms is None else entry.position_start_ms
                )
                end_bound = (
                    _RL_OPEN_END_MS
                    if entry.position_end_ms is None
                    else entry.position_end_ms
                )
                if begin_bound > group_start or end_bound < group_end:
                    continue
                if best is None:
                    best = (order, entry, span, group_start, group_end)
                    continue
                if best[2] != span:
                    # N3 skips any entry shorter than the one already chosen.
                    continue
                best_entry = best[1]
                best_begin = (
                    0
                    if best_entry.position_start_ms is None
                    else best_entry.position_start_ms
                )
                best_end = (
                    _RL_OPEN_END_MS
                    if best_entry.position_end_ms is None
                    else best_entry.position_end_ms
                )
                if (group_start - begin_bound) < (group_start - best_begin) or (
                    (group_start - begin_bound) == (group_start - best_begin)
                    and (end_bound - group_end) < (best_end - group_end)
                ):
                    best = (order, entry, span, group_start, group_end)
                elif (
                    begin_bound == best_begin
                    and end_bound == best_end
                    and best[0] in matched_orders
                    and order not in matched_orders
                    and _ruby_entry_identity(entry) == _ruby_entry_identity(best_entry)
                ):
                    # Exact tie with an identical twin: consume each repeat once.
                    best = (order, entry, span, group_start, group_end)
            if best is None:
                index += 1
                continue
            order, entry, span, group_start, group_end = best
            matched_orders.add(order)
            resolved.append(
                (
                    order,
                    replace(
                        entry.ruby,
                        pos_start_ms=group_start,
                        pos_end_ms=group_end,
                        target_line_index=line_index,
                        target_char_start=index,
                        target_char_end=index + span,
                    ),
                )
            )
            index += span

    matched_identities = {
        _ruby_entry_identity(entries[order]) for order in matched_orders
    }
    unmatched = [
        (order, entry.ruby)
        for order, entry in enumerate(entries)
        if order not in matched_orders
        and _ruby_entry_identity(entry) not in matched_identities
    ]
    combined = unmatched + resolved
    combined.sort(key=lambda item: item[0])
    return [ruby for _order, ruby in combined]


def _ruby_entry_identity(entry: _ParsedRubyEntry) -> tuple:
    """Every field an ``@RubyN`` entry carries; equal identities are true twins."""

    ruby = entry.ruby
    return (
        ruby.kanji,
        ruby.reading,
        tuple(ruby.reading_parts),
        tuple(ruby.reading_part_ms),
        entry.position_start_ms,
        entry.position_end_ms,
    )


def _backfill_leader_checkpoint_ms(
    lines: list[TimingLine], rubies: list[RubyAnnotation]
) -> None:
    """用已定位 ``@Ruby`` 的 mora 时间戳恢复共享块的 leader checkpoint 与段边界。

    LRC 正文只保留每字第一个时间戳；leader 打到 mora 级的额外 checkpoint 只存
    在于读音串。这里把 leader 的全部 checkpoint 回填到 ``TimingChar``，并把
    「leader + 右侧无独立时间戳后随」标成共享时间块——共享块重切时最后一个
    **块内** checkpoint 给切点保底（见 :func:`compute_char_intervals`），否则
    末段假名会被钳成零时长（扫光瞬跳），后随字符也从 codepoint 等分点提前起笔。
    注意词级 ruby（如 ``センセーション,Sen[..]s[..]a[..]tion``）的段边界常与
    正文下一显式时间戳同源同值，回填出的末 checkpoint 会等于块尾；这类
    checkpoint 不携带块内分时信息，由重切端排除在保底候选之外。
    """

    for ruby in rubies:
        if not ruby.reading_part_ms:
            continue
        if ruby.target_line_index is None or not (
            0 <= ruby.target_line_index < len(lines)
        ):
            continue
        line = lines[ruby.target_line_index]
        if ruby.target_char_start is None or not (
            0 <= ruby.target_char_start < len(line.chars)
        ):
            continue
        leader = line.chars[ruby.target_char_start]
        if leader.start_ms != ruby.pos_start_ms:
            continue

        # 演唱段：leader 起到下一个显式时间戳字符（不含）。
        segment_end = ruby.target_char_start + 1
        while (
            segment_end < len(line.chars)
            and not line.chars[segment_end].explicit_start
        ):
            segment_end += 1
        segment = line.chars[ruby.target_char_start:segment_end]

        # 段的演唱终点：下一显式时间戳字符的起点；段在行尾时用行尾。
        if segment_end < len(line.chars):
            span_end = line.chars[segment_end].start_ms
        elif line.end_ms is not None:
            span_end = line.end_ms
        else:
            span_end = segment[-1].start_ms + 500
        if span_end <= leader.start_ms:
            continue

        checkpoints = [leader.start_ms]
        for relative_ms in ruby.reading_part_ms:
            timestamp = leader.start_ms + int(relative_ms)
            checkpoints.append(max(checkpoints[-1], min(span_end, timestamp)))
        leader.checkpoint_ms = checkpoints

        if len(segment) < 2:
            continue
        for offset, ch in enumerate(segment):
            ch.source_span_start_ms = leader.start_ms
            ch.source_span_end_ms = span_end
            ch.source_span_index = offset
            ch.source_span_count = len(segment)


def _base_char_span(line: TimingLine, index: int, kanji: str) -> Optional[int]:
    """Characters consumed if ``kanji`` is a prefix at ``index``, else ``None``.

    The base text has to land on character boundaries: our characters are N3
    text elements (a combining sequence is one character), so a partial overlap
    is not a match rather than a fractional one.
    """

    remaining = kanji
    count = 0
    while remaining and index + count < len(line.chars):
        text = line.chars[index + count].text
        if not text or not remaining.startswith(text):
            return None
        remaining = remaining[len(text):]
        count += 1
    if remaining or count == 0:
        return None
    return count
