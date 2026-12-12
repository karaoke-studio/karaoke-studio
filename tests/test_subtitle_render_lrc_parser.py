"""Tests for ``krok_helper.subtitle_render.sources.subtitles`` Nicokara LRC parser."""

from __future__ import annotations

import pytest

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import timing_line_start_ms
from krok_helper.subtitle_render.engine.guide.metrics import vector_glyph_width
from krok_helper.subtitle_render.engine.ruby.selection import (
    active_rubies_for_line,
    ruby_target_indices,
)
from krok_helper.subtitle_render.engine.timing.timeline import compute_char_intervals
from krok_helper.subtitle_render.sources.subtitles import (
    apply_head_offset,
    load_nicokara_lrc,
    parse_nicokara_lrc,
)


# ---------------------------------------------------------------------------
# 基本时间戳 / 行结构
# ---------------------------------------------------------------------------


def test_parse_single_line_with_start_and_end_ts():
    text = "[00:01:00]あ[00:01:50]い[00:02:00]\n"
    track = parse_nicokara_lrc(text)

    assert len(track.lines) == 1
    line = track.lines[0]
    assert [c.text for c in line.chars] == ["あ", "い"]
    assert [c.start_ms for c in line.chars] == [1000, 1500]
    assert line.end_ms == 2000
    assert line.singer_label is None
    assert not line.is_blank


def test_minutes_two_digit_timestamps():
    # 12:34:56 → (12*60+34)*1000 + 56*10 = 754_560 ms
    text = "[12:34:56]終[12:35:00]\n"
    track = parse_nicokara_lrc(text)
    assert track.lines[0].chars[0].start_ms == 754_560
    assert track.lines[0].end_ms == 755_000


def test_multi_char_block_is_evenly_spread_until_next_timestamp():
    text = "[00:38:05]どう[00:38:32]し[00:38:37]\n"
    track = parse_nicokara_lrc(text)
    line = track.lines[0]

    assert [c.text for c in line.chars] == ["ど", "う", "し"]
    assert [c.start_ms for c in line.chars] == [38_050, 38_185, 38_320]
    assert all(c.source_span_start_ms is None for c in line.chars)
    assert line.chars[2].source_span_start_ms is None
    assert line.chars[2].source_span_count == 1
    assert line.end_ms == 38_370


def test_parser_preserves_explicit_n3_main_text_boundaries():
    """N3 only lets ruby retime the base text when its inner boundaries are absent."""
    text = "[00:06:22]メ[00:06:47]ロ[00:06:74]デ[00:06:92]ィー[00:07:61]\n"

    line = parse_nicokara_lrc(text).lines[0]

    assert [char.text for char in line.chars] == list("メロディー")
    assert [char.explicit_start for char in line.chars] == [
        True,
        True,
        True,
        True,
        False,
    ]
    assert [char.explicit_end for char in line.chars] == [
        True,
        True,
        True,
        False,
        True,
    ]


def test_blank_lines_preserved():
    text = "[00:01:00]あ[00:01:50]\n\n[00:02:00]い[00:02:50]\n"
    track = parse_nicokara_lrc(text)
    assert len(track.lines) == 3
    assert track.lines[1].is_blank
    assert track.lines[1].chars == []
    assert track.lines[1].end_ms is None


def test_char_count_and_non_blank_line_count():
    text = "[00:00:00]a[00:00:50]b[00:01:00]\n\n[00:02:00]c[00:02:50]\n"
    track = parse_nicokara_lrc(text)
    assert track.char_count == 3
    assert track.non_blank_line_count == 2


# ---------------------------------------------------------------------------
# 行内停顿释放 + 演唱者标签
# ---------------------------------------------------------------------------


def test_pause_release_timestamp_attached_to_previous_char():
    # 字 1 在 1.00 起、1.50 释放（呼吸）；字 2 在 1.80 重起
    text = "[00:01:00]あ[00:01:50][00:01:80]い[00:02:00]\n"
    track = parse_nicokara_lrc(text)
    chars = track.lines[0].chars
    assert chars[0].text == "あ"
    assert chars[0].start_ms == 1000
    assert chars[0].pause_release_ms == 1500
    assert chars[1].text == "い"
    assert chars[1].start_ms == 1800
    assert chars[1].pause_release_ms is None
    assert track.lines[0].end_ms == 2000


def test_singer_label_at_line_start():
    text = "【ボーカル】[00:01:00]あ[00:01:50]\n"
    track = parse_nicokara_lrc(text)
    line = track.lines[0]
    assert line.singer_label == "ボーカル"
    assert line.singer_id == 0
    # 无 @Emoji 触发的标签默认保留可见文本（角色切换仍生效）
    assert "".join(c.text for c in line.chars) == "【ボーカル】あ"


def test_singer_label_persists_until_next_label():
    text = (
        "【A】\n"
        "[00:01:00]あ[00:01:50]\n"
        "[00:02:00]い[00:02:50]\n"
        "【B】[00:03:00]う[00:03:50]\n"
    )
    track = parse_nicokara_lrc(text)

    assert track.lines[1].singer_label == "A"
    assert track.lines[1].singer_id == 0
    assert track.lines[2].singer_label == "A"
    assert track.lines[2].singer_id == 0
    assert track.lines[3].singer_label == "B"
    assert track.lines[3].singer_id == 1
    assert track.singer_options == [(0, "A"), (1, "B")]


# ---------------------------------------------------------------------------
# tail 元数据
# ---------------------------------------------------------------------------


def test_tail_metadata_parsed():
    text = (
        "[00:01:00]a[00:01:50]\n"
        "\n"
        "@Title=タイトル\n"
        "@Artist=歌手\n"
        "@Album=アルバム\n"
        "@TaggingBy=Me\n"
        "@SilencemSec=1500\n"
    )
    track = parse_nicokara_lrc(text)
    assert track.meta.title == "タイトル"
    assert track.meta.artist == "歌手"
    assert track.meta.album == "アルバム"
    assert track.meta.tagging_by == "Me"
    assert track.meta.silence_ms == 1500


def test_offset_positive_and_negative():
    pos = parse_nicokara_lrc("[00:00:00]a[00:00:50]\n\n@Offset=+250\n")
    neg = parse_nicokara_lrc("[00:00:00]a[00:00:50]\n\n@Offset=-300\n")
    zero = parse_nicokara_lrc("[00:00:00]a[00:00:50]\n")
    assert pos.meta.offset_ms == 250
    assert neg.meta.offset_ms == -300
    assert zero.meta.offset_ms == 0


def test_custom_tail_lines_preserved():
    text = (
        "[00:00:00]a[00:00:50]\n"
        "\n"
        "@Title=Foo\n"
        "% comment line\n"
        "@Offset=+100\n"
    )
    track = parse_nicokara_lrc(text)
    assert "% comment line" in track.meta.custom


@pytest.mark.parametrize("placement", ["header", "tail", "both"])
def test_metadata_can_precede_lyrics_without_swallowing_body(placement):
    body = "[00:01:00]あ[00:02:00]\n\n[00:03:00]い[00:04:00]\n"
    metadata = "@Title=曲名\n@Offset=-200\n"
    text = metadata + body if placement != "tail" else body + metadata
    if placement == "both":
        text += "\n@Artist=歌手\n% comment line\n"

    track = parse_nicokara_lrc(text)

    assert ["".join(char.text for char in line.chars) for line in track.lines] == [
        "あ", "", "い",
    ]
    assert track.meta.title == "曲名"
    assert track.meta.offset_ms == -200
    if placement == "both":
        assert track.meta.artist == "歌手"
        assert track.meta.custom == ["% comment line"]


def test_metadata_without_lyrics_preserves_custom_tail():
    track = parse_nicokara_lrc("@Title=曲名\n% comment line\n@Ruby1=恋,こい\n")

    assert track.lines == []
    assert track.meta.title == "曲名"
    assert track.meta.custom == ["% comment line"]


def test_body_internal_blank_lines_not_swallowed_by_tail():
    # body 中也可以有空行（用户排版意图），不能被尾部元数据吸走
    text = (
        "[00:01:00]a[00:01:50]\n"
        "\n"
        "[00:02:00]b[00:02:50]\n"
        "\n"
        "@Title=Foo\n"
    )
    track = parse_nicokara_lrc(text)
    # body: 3 行（含中间一条空行）
    assert len(track.lines) == 3
    assert track.lines[1].is_blank
    assert track.meta.title == "Foo"


# ---------------------------------------------------------------------------
# @HeadOffset（行首时间戳偏移，N3 语义：仅首字受影响）
# ---------------------------------------------------------------------------


def test_head_offset_tag_parsed_case_insensitive_and_signed():
    lower = parse_nicokara_lrc("[00:00:00]a[00:00:50]\n\n@headoffset=-500\n")
    upper = parse_nicokara_lrc("[00:00:00]a[00:00:50]\n\n@HEADOFFSET=+250\n")
    mixed = parse_nicokara_lrc("[00:00:00]a[00:00:50]\n\n@HeadOffset=+1200\n")
    assert lower.meta.head_offset_ms == -500
    assert upper.meta.head_offset_ms == 250
    assert mixed.meta.head_offset_ms == 1200
    # 识别为标准标签后不再落入 custom
    assert lower.meta.custom == []


def test_head_offset_parse_keeps_raw_timestamps():
    # parse 层保持原始时间戳；烘焙只发生在 load 入口（apply_head_offset）
    text = "[00:10:00]あ[00:10:50]い[00:11:00]\n\n@HeadOffset=-500\n"
    track = parse_nicokara_lrc(text)
    assert [c.start_ms for c in track.lines[0].chars] == [10_000, 10_500]


def test_head_offset_shifts_first_timed_group_only():
    text = "[00:10:00]あ[00:10:50]い[00:11:00]\n\n@HeadOffset=-500\n"
    track = parse_nicokara_lrc(text)
    apply_head_offset(track)
    assert [c.start_ms for c in track.lines[0].chars] == [9_500, 10_500]
    assert track.lines[0].end_ms == 11_000


def test_head_offset_positive_clamped_to_next_timestamp():
    text = "[00:10:00]あ[00:10:50]い[00:11:00]\n\n@HeadOffset=+600\n"
    track = parse_nicokara_lrc(text)
    apply_head_offset(track)
    # 10.00 + 600ms 越过第二个时间戳 10.50，钳制到 10.50 保持走字单调
    assert [c.start_ms for c in track.lines[0].chars] == [10_500, 10_500]


def test_head_offset_negative_clamped_to_zero():
    text = "[00:01:00]あ[00:01:50]い[00:02:00]\n\n@HeadOffset=-1500\n"
    track = parse_nicokara_lrc(text)
    apply_head_offset(track)
    assert [c.start_ms for c in track.lines[0].chars] == [0, 1_500]


def test_head_offset_shifts_leading_inherited_chars_together():
    # さ/よ 是行首无时间戳继承字，与首个带时间戳字「な」共享 10.00，整组平移
    text = "さよ[00:10:00]な[00:10:50]ら[00:11:00]\n\n@HeadOffset=-400\n"
    track = parse_nicokara_lrc(text)
    apply_head_offset(track)
    assert [c.text for c in track.lines[0].chars] == list("さよなら")
    assert [c.start_ms for c in track.lines[0].chars] == [9_600, 9_600, 9_600, 10_500]


def test_head_offset_first_char_of_interpolated_block_only():
    # 「どう」共享一个时间块被等分（38.05 / 38.185），只移首字
    text = "[00:38:05]どう[00:38:32]し[00:38:37]\n\n@HeadOffset=-1000\n"
    track = parse_nicokara_lrc(text)
    apply_head_offset(track)
    assert [c.start_ms for c in track.lines[0].chars] == [37_050, 38_185, 38_320]


def test_head_offset_applies_per_line_across_blank():
    text = "[00:01:00]あ[00:01:50]\n\n[00:02:00]い[00:02:50]\n\n@HeadOffset=-200\n"
    track = parse_nicokara_lrc(text)
    apply_head_offset(track)
    assert track.lines[0].chars[0].start_ms == 800
    assert track.lines[2].chars[0].start_ms == 1_800


def test_head_offset_moves_ruby_at_line_head():
    text = (
        "[00:03:00]漢[00:04:00]字[00:05:00]\n"
        "\n"
        "@Ruby1=漢,かん,[00:03:00],[00:04:00]\n"
        "@HeadOffset=-300\n"
    )
    track = parse_nicokara_lrc(text)
    apply_head_offset(track)
    ruby = track.rubies[0]
    assert track.lines[0].chars[0].start_ms == 2_700
    # 挂在行首时间戳上的 ruby 起点同步平移；词尾界 4.00 不动
    assert ruby.pos_start_ms == 2_700
    assert ruby.pos_end_ms == 4_000


def test_head_offset_updates_intervals_and_line_start():
    text = "[00:10:00]あ[00:10:50]い[00:11:00]\n\n@HeadOffset=-500\n"
    track = parse_nicokara_lrc(text)
    apply_head_offset(track)
    intervals = compute_char_intervals(track.lines[0])
    # 首字走字窗口被拉长到第二个时间戳，第二字不受影响
    assert intervals == [(9_500, 10_500), (10_500, 11_000)]
    assert timing_line_start_ms(track.lines[0]) == 9_500


def test_head_offset_zero_or_absent_is_noop():
    zero = parse_nicokara_lrc("[00:01:00]a[00:01:50]\n\n@HeadOffset=+0\n")
    apply_head_offset(zero)
    absent = parse_nicokara_lrc("[00:01:00]a[00:01:50]\n")
    apply_head_offset(absent)
    assert zero.lines[0].chars[0].start_ms == 1_000
    assert absent.lines[0].chars[0].start_ms == 1_000


def test_load_nicokara_lrc_applies_head_offset(tmp_path):
    path = tmp_path / "head.lrc"
    path.write_text(
        "[00:10:00]あ[00:10:50]い[00:11:00]\n\n@HeadOffset=-500\n",
        encoding="utf-8-sig",
    )
    track = load_nicokara_lrc(path)
    assert [c.start_ms for c in track.lines[0].chars] == [9_500, 10_500]
    assert track.meta.head_offset_ms == -500


# ---------------------------------------------------------------------------
# @Ruby
# ---------------------------------------------------------------------------


def test_ruby_simple_entry():
    text = (
        "[00:03:00]漢[00:04:00]\n"
        "\n"
        "@Ruby1=漢,かん,[00:03:00],[00:04:00]\n"
    )
    track = parse_nicokara_lrc(text)
    assert len(track.rubies) == 1
    r = track.rubies[0]
    assert r.kanji == "漢"
    assert r.reading == "かん"
    assert r.reading_part_ms == []
    assert r.reading_parts == ["かん"]
    assert r.pos_start_ms == 3000
    assert r.pos_end_ms == 4000


def test_ruby_with_mora_timestamps_in_reading():
    text = (
        "[00:03:00]漢[00:04:00]字[00:05:00]\n"
        "\n"
        "@Ruby1=漢字,か[00:00:50]ん[00:01:50]じ,[00:03:00],[00:05:00]\n"
    )
    track = parse_nicokara_lrc(text)
    r = track.rubies[0]
    assert r.kanji == "漢字"
    # 读音内部的 mora ts 被剥离，但毫秒序列按 ruby 组起点保留为相对时间
    assert r.reading == "かんじ"
    assert r.reading_part_ms == [500, 1500]
    assert r.reading_parts == ["か", "ん", "じ"]
    assert r.pos_start_ms == 3000
    assert r.pos_end_ms == 5000


def test_ruby_mora_timestamps_backfill_leader_checkpoint_ms():
    """@Ruby 的 mora 时间戳回填共享块 leader，重切时给切点保底。

    ``[00:10:00]今、[00:11:00]`` 是两字共享块，等宽时宽度加权切点在 10.50s；
    ま 的 mora 时间戳 10.60s 晚于切点。没有回填时今被切在 10.50s、ま 被
    钳成零时长（扫光瞬跳）；回填后 [10.6, 11.0] 在「今末段」与顿号间分摊。
    """

    from krok_helper.subtitle_render.engine.timing.timeline import compute_char_intervals

    text = (
        "[00:10:00]今、[00:11:00]日[00:11:40]\n"
        "\n"
        "@Ruby1=今,い[00:00:60]ま,[00:10:00],[00:11:00]\n"
        "@Ruby2=日,か[00:00:40]ん,[00:11:00],[00:11:40]\n"
    )
    track = parse_nicokara_lrc(text)
    line = track.lines[0]
    assert [(c.text, c.checkpoint_ms) for c in line.chars] == [
        ("今", [10_000, 10_600]),
        ("、", None),
        # 日也是多 mora leader；行尾无后随字符，按单成员段回填。
        ("日", [11_000, 11_400]),
    ]
    # 今、被标成共享块，段尾是下一锚点 11.0s。
    leader = line.chars[0]
    assert (
        leader.source_span_start_ms,
        leader.source_span_end_ms,
        leader.source_span_index,
        leader.source_span_count,
    ) == (10_000, 11_000, 0, 2)
    assert line.chars[1].source_span_count == 2

    intervals = compute_char_intervals(line, [1] * len(line.chars))
    # 等宽下 [10.6, 11.0] 按「今末段 50 : 顿号 100」分摊 → ま 唱到 10.733s，
    # 顿号接棒到块尾——顺序推进，不同时起笔。
    assert intervals[:2] == [
        (10_000, 10_733),
        (10_733, 11_000),
    ]


def test_word_ruby_part_boundary_at_block_end_keeps_follower_walk():
    """回归：词级 @Ruby 的段边界与正文时间戳同值时，共享块后随字不得零时长。

    ``[00:26:21]セン[00:26:54]セ...`` + ``@Ruby1=センセーション,Sen[00:00:33]s[00:00:51]a[00:00:71]tion``：
    正文时间戳本就从 mora 边界导出，回填出的 leader checkpoint 全部被钳到块尾
    26.54s。修复前切点保底把「checkpoint == 块尾」当成 leader 唱满整块的信号，
    セ 独占共享块、ン 拿到 (26540, 26540) 零时长——走字直接跳过 ン（2026-10
    修复，同型的 ローテーション/ロー 亦然）。修复后 セン 与其他自动填充块一样
    按字宽顺序走字。
    """

    from krok_helper.subtitle_render.engine.timing.timeline import compute_char_intervals

    text = (
        "[00:26:21]セン[00:26:54]セ[00:26:72]ー[00:26:92]ション[00:27:12]\n"
        "\n"
        "@Ruby1=センセーション,Sen[00:00:33]s[00:00:51]a[00:00:71]tion\n"
    )
    track = parse_nicokara_lrc(text)
    line = track.lines[0]
    assert "".join(c.text for c in line.chars) == "センセーション"
    # 回填保持原样：leader 带词级 checkpoint（越界值被钳到块尾），由重切端
    # 排除在保底候选之外。
    assert line.chars[0].checkpoint_ms == [26_210, 26_540, 26_540, 26_540]
    assert line.chars[1].text == "ン"

    intervals = compute_char_intervals(line, [1] * len(line.chars))
    # セン 共享块按字宽各分一半：ン 有完整的后半窗口（修复前为零时长）。
    assert intervals[0] == (26_210, 26_375)
    assert intervals[1] == (26_375, 26_540)
    # 整行不存在零时长的可见字符（空格等无墨水字符除外）。
    assert all(
        end > start
        for ch, (start, end) in zip(line.chars, intervals)
        if ch.text.strip()
    )


def test_ruby_entry_without_position_resolves_to_its_occurrence():
    """A position-less entry is still pinned to the character it landed on.

    N3 runs every entry -- bounded or not -- through the same position-driven
    scan, so the annotation ends up owning a concrete character range and its
    own wipe interval.  Leaving it "global" is what let a short entry's reading
    be drawn on top of a longer entry's base text.
    """

    text = (
        "[00:03:00]哀[00:04:00]\n"
        "\n"
        "@Ruby1=哀,か[00:00:29]な\n"
    )
    track = parse_nicokara_lrc(text)
    assert len(track.rubies) == 1
    r = track.rubies[0]
    assert r.kanji == "哀"
    assert r.reading == "かな"
    assert r.reading_part_ms == [290]
    assert r.reading_parts == ["か", "な"]
    assert r.pos_start_ms == 3000
    assert r.pos_end_ms == 4000
    assert (r.target_char_start, r.target_char_end) == (0, 1)


def test_ruby_consecutive_timestamps_preserve_empty_parts():
    text = (
        "[00:03:00]寿[00:04:00]\n"
        "\n"
        "@Ruby1=寿,す[00:00:15][00:00:30],[00:03:00],[00:04:00]\n"
    )
    ruby = parse_nicokara_lrc(text).rubies[0]

    assert ruby.reading == "す"
    assert ruby.reading_part_ms == [150, 300]
    assert ruby.reading_parts == ["す", "", ""]


def test_multiple_ruby_entries():
    text = (
        "[00:00:00]a[00:00:50]\n"
        "\n"
        "@Ruby1=漢,かん,[00:01:00],[00:02:00]\n"
        "@Ruby2=字,じ,[00:03:00],[00:04:00]\n"
    )
    track = parse_nicokara_lrc(text)
    assert len(track.rubies) == 2
    assert track.rubies[0].kanji == "漢"
    assert track.rubies[1].kanji == "字"


def test_rl_open_ruby_ranges_include_boundary_and_later_entry_wins():
    text = (
        "[00:01:00]子[00:02:00]\n"
        "[00:03:00]迷[00:04:00]子[00:05:00]\n"
        "\n"
        "@Ruby1=子,こ,,[00:04:00]\n"
        "@Ruby2=子,ご,[00:04:00]\n"
    )

    track = parse_nicokara_lrc(text)

    assert [
        (ruby.reading, ruby.pos_start_ms, ruby.pos_end_ms)
        for ruby in track.rubies
    ] == [
        ("こ", 1_000, 2_000),
        ("ご", 4_000, 5_000),
    ]


# ---------------------------------------------------------------------------
# 编码 / 换行
# ---------------------------------------------------------------------------


def test_bom_stripped():
    text = "﻿[00:01:00]a[00:01:50]\n"
    track = parse_nicokara_lrc(text)
    assert track.lines[0].chars[0].text == "a"
    assert track.lines[0].chars[0].start_ms == 1000


def test_crlf_line_endings():
    text = "[00:01:00]a[00:01:50]\r\n\r\n@Title=Foo\r\n"
    track = parse_nicokara_lrc(text)
    assert track.lines[0].chars[0].text == "a"
    assert track.meta.title == "Foo"


def test_load_nicokara_lrc_from_file(tmp_path):
    # 与 SUG NicokaraExporter 一致：UTF-8-BOM + CRLF + 末尾换行
    body = "[00:01:00]a[00:01:50]b[00:02:00]"
    tail = "@Title=Foo\r\n@Offset=+100\r\n"
    content = body + "\r\n\r\n" + tail
    raw = b"\xef\xbb\xbf" + content.encode("utf-8")
    path = tmp_path / "demo.lrc"
    path.write_bytes(raw)

    track = load_nicokara_lrc(path)
    assert len(track.lines) == 1
    assert track.char_count == 2
    assert track.meta.title == "Foo"
    assert track.meta.offset_ms == 100


def test_load_nicokara_lrc_normalizes_only_fully_reversed_boundaries(tmp_path):
    reversed_path = tmp_path / "reversed.lrc"
    reversed_path.write_text(
        "[00:04:00]A[00:03:00]B[00:02:00]C[00:01:00]\n",
        encoding="utf-8",
    )
    line = load_nicokara_lrc(reversed_path).lines[0]
    assert [char.start_ms for char in line.chars] == [1000, 2000, 3000]
    assert line.end_ms == 4000
    assert line.wipe_reverse is True

    invalid_path = tmp_path / "invalid-reversed.lrc"
    invalid_path.write_text(
        "[00:03:00]A[00:02:00]B[00:01:00]C[00:04:00]\n",
        encoding="utf-8",
    )
    invalid = load_nicokara_lrc(invalid_path).lines[0]
    assert [char.start_ms for char in invalid.chars] == [3000, 2000, 1000]
    assert invalid.end_ms == 4000
    assert invalid.wipe_reverse is False


# ---------------------------------------------------------------------------
# 健壮性
# ---------------------------------------------------------------------------


def test_empty_string_yields_empty_track():
    track = parse_nicokara_lrc("")
    assert track.lines == []
    assert track.rubies == []
    assert track.meta.title is None


def test_only_metadata_no_body():
    track = parse_nicokara_lrc("@Title=Foo\n@Artist=Bar\n")
    assert track.lines == []
    assert track.meta.title == "Foo"
    assert track.meta.artist == "Bar"


def test_parser_does_not_precompute_page_or_section_breaks():
    track = parse_nicokara_lrc(
        "[00:00:00]a[00:00:50]\n"
        "[00:01:00]b[00:01:50]\n"
        "[00:10:00]c[00:10:50]\n"
    )

    assert [line.break_before for line in track.lines] == ["none", "none", "none"]


def test_malformed_ruby_entry_silently_skipped():
    # 字段数 < 4 → 跳过，不抛
    text = "[00:00:00]a[00:00:50]\n\n@Ruby1=incomplete\n"
    track = parse_nicokara_lrc(text)
    assert track.rubies == []


# ---------------------------------------------------------------------------
# 角色 / 配色 标签（行内 【N配色】，逐字 role_label）
# ---------------------------------------------------------------------------


def test_role_label_assigned_per_char_and_switches_midline():
    # 一行内从 1配色 切到 2配色（标签前后都有 [ts]，与实际格式一致）。
    # 无 @Emoji 触发的标签保留可见文本，且与后续字符同属切换后的角色。
    text = "【1配色】[00:01:00]あ[00:01:50]い[00:02:00]【2配色】[00:02:50]う[00:03:00]\n"
    track = parse_nicokara_lrc(text)
    line = track.lines[0]
    assert "".join(c.text for c in line.chars) == "【1配色】あい【2配色】う"
    assert [(c.text, c.role_label) for c in line.chars] == [
        ("【", "1配色"),
        ("1", "1配色"),
        ("配", "1配色"),
        ("色", "1配色"),
        ("】", "1配色"),
        ("あ", "1配色"),
        ("い", "1配色"),
        ("【", "2配色"),
        ("2", "2配色"),
        ("配", "2配色"),
        ("色", "2配色"),
        ("】", "2配色"),
        ("う", "2配色"),
    ]


def test_role_label_embedded_after_space_is_rendered_as_kept_tag_text():
    # 标签保留可见文本（角色切换仍按标签位置切），空格锚点保持原有时间戳。
    text = (
        "【1配色】[01:23:66]今[01:24:61] 【3配色】[01:25:19]歩[01:25:94]き[01:26:58]\n"
    )
    track = parse_nicokara_lrc(text)
    line = track.lines[0]

    assert "".join(c.text for c in line.chars) == "【1配色】今 【3配色】歩き"
    texts = [c.text for c in line.chars]
    assert texts.index("今") == 5
    assert line.chars[6].text == " "
    assert line.chars[6].start_ms == 84_610
    assert next(c for c in line.chars if c.text == "歩").start_ms == 85_190


def test_role_label_carries_across_lines():
    # 第二行没有标签，应继承第一行的 1配色
    text = "【1配色】[00:01:00]あ[00:01:50]\n[00:02:00]い[00:02:50]\n"
    track = parse_nicokara_lrc(text)
    assert track.lines[0].chars[0].role_label == "1配色"
    assert track.lines[1].chars[0].role_label == "1配色"


def test_track_role_options_dedup_in_order():
    text = (
        "【1配色】[00:01:00]あ[00:01:50]\n"
        "【2配色】[00:02:00]い[00:02:50]\n"
        "【1配色】[00:03:00]う[00:03:50]\n"
    )
    track = parse_nicokara_lrc(text)
    assert track.role_options == ["1配色", "2配色"]


# ---------------------------------------------------------------------------
# 真实 nicokara3 文件兼容（对照 SUG submodule NicokaraParser）
# ---------------------------------------------------------------------------


def test_dot_separated_timestamps_are_parsed():
    # 标准 LRC 点号厘秒 [MM:SS.CC]——旧实现只认冒号，整篇匹配不到 ts → 正文全丢。
    track = parse_nicokara_lrc("[00:01.00]あ[00:01.50]い[00:02.00]\n")
    line = track.lines[0]
    assert "".join(c.text for c in line.chars) == "あい"
    assert line.chars[0].start_ms == 1_000
    assert line.chars[1].start_ms == 1_500
    assert line.end_ms == 2_000


def test_millisecond_three_digit_timestamps():
    # 点号 3 位 = 毫秒（原样），2 位 = 厘秒（×10）。
    track = parse_nicokara_lrc("[00:01.250]あ[00:01.500]\n")
    assert track.lines[0].chars[0].start_ms == 1_250
    assert track.lines[0].end_ms == 1_500


def test_leading_text_before_first_timestamp_is_kept():
    # 行首在第一个 [ts] 之前的字符（连读 / 空格）不能被丢（正文漏字修复）。
    track = parse_nicokara_lrc(" [00:00:50]あ[00:00:80]い[00:01:00]\n")
    line = track.lines[0]
    assert "".join(c.text for c in line.chars) == " あい"
    assert line.chars[0].text == " "
    assert line.chars[0].start_ms == 500  # 行首字符以第一个 ts 为起点


def test_leading_text_starts_at_first_timestamp_like_n3():
    track = parse_nicokara_lrc(
        "[00:01:00]あ[00:02:00]\n"
        " い[00:03:00]う[00:04:00]\n"
    )
    line = track.lines[1]

    assert "".join(c.text for c in line.chars) == " いう"
    assert [c.start_ms for c in line.chars[:2]] == [3_000, 3_000]
    assert all(c.source_span_start_ms is None for c in line.chars)


def test_leading_text_is_not_mistaken_for_unclosed_trailing_block():
    track = parse_nicokara_lrc("xy[00:03:00]う[00:04:00]\n")
    line = track.lines[0]

    assert [c.text for c in line.chars] == ["x", "y", "う"]
    assert [c.start_ms for c in line.chars] == [3_000, 3_000, 3_000]
    assert line.end_ms == 4_000


def test_missing_line_end_borrows_next_line_start():
    track = parse_nicokara_lrc(
        "[00:01:00]あ\n"
        "\n"
        "[00:03:00]い[00:04:00]\n"
    )

    assert track.lines[0].end_ms == 3_000


def test_trailing_multi_char_block_without_line_end_uses_n3_count_split():
    track = parse_nicokara_lrc(
        "[00:01:00]This [00:01:20]love\n"
        "[00:02:00]Next[00:02:50]\n"
    )
    line = track.lines[0]

    assert "".join(ch.text for ch in line.chars) == "This love"
    assert line.end_ms == 2_000
    assert [
        (
            ch.text,
            ch.start_ms,
            ch.source_span_start_ms,
        )
        for ch in line.chars[-4:]
    ] == [
        ("l", 1_200, None),
        ("o", 1_400, None),
        ("v", 1_600, None),
        ("e", 1_800, None),
    ]


def test_explicit_timed_space_keeps_its_own_n3_interval():
    track = parse_nicokara_lrc("[00:01:00]も[00:01:40] [00:02:00]憧[00:02:50]\n")
    line = track.lines[0]

    assert "".join(ch.text for ch in line.chars) == "も 憧"
    assert [
        (
            ch.text,
            ch.start_ms,
            ch.source_span_start_ms,
        )
        for ch in line.chars[:2]
    ] == [
        ("も", 1_000, None),
        (" ", 1_400, None),
    ]
    assert line.chars[2].start_ms == 2_000


def test_untimed_space_inside_shared_block_consumes_no_n3_wipe_time():
    track = parse_nicokara_lrc("[00:01:00]a b[00:02:00]\n")
    line = track.lines[0]

    assert [ch.text for ch in line.chars] == ["a", " ", "b"]
    assert [ch.start_ms for ch in line.chars] == [1_000, 1_500, 1_500]
    assert line.end_ms == 2_000


def test_combining_sequence_is_one_n3_timed_text_element():
    track = parse_nicokara_lrc("[00:01:00]か\u3099き[00:02:00]\n")
    line = track.lines[0]

    # 组合序列仍是一个 N3 计时元素；加载入口现在进一步把分解形 NFC 组合
    # 成合成形（が），与直接输入合成形的排版/走字完全一致（issue #14）。
    assert [ch.text for ch in line.chars] == ["が", "き"]
    assert [ch.start_ms for ch in line.chars] == [1_000, 1_500]


def test_emoji_variation_and_non_bmp_symbols_are_single_timed_elements():
    track = parse_nicokara_lrc("[00:01:00]❄️🔯[00:02:00]\n")
    line = track.lines[0]

    assert [ch.text for ch in line.chars] == ["❄️", "🔯"]
    assert [ch.start_ms for ch in line.chars] == [1_000, 1_500]


def test_emoji_tag_not_parsed_as_body_and_kept_in_custom():
    # @Emoji 行（歌手→图定义）应归入尾部元数据，不污染正文，并保留以便 round-trip。
    text = (
        "【sv1】[00:00:50]あ[00:01:00]\n"
        "\n"
        "@Emoji=【sv1】,sv1.png,,zoom=110\n"
        "@Ruby1=亜,あ\n"
    )
    track = parse_nicokara_lrc(text)
    # 正文只有 1 条有字符的行，没有把 @Emoji 当成正文
    body_text = ["".join(c.text for c in ln.chars) for ln in track.lines if ln.chars]
    assert body_text == ["あ"]
    assert any("@Emoji=" in c for c in track.meta.custom)
    assert len(track.rubies) == 1


def test_load_lrc_applies_emoji_role_tag_to_explicit_singer_line(tmp_path):
    """行首歌手标签同样原位替换为头像（SHINTA 规格：出现一次换一次）。"""
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "lead.png").write_bytes(b"fake")
    lrc.write_text(
        "【A】[00:01:00]●[00:01:50]a[00:02:00]\n"
        "[00:03:00]b[00:04:00]\n"
        "\n"
        "@Emoji=【A】,lead.png,,Zoom=120,NoDecor,MarginRight=7,MarginBottom=20\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)

    first = track.lines[0]
    assert first.guide_symbol is None
    assert [(c.text, c.start_ms) for c in first.chars] == [("【A】", 1000), ("●", 1000), ("a", 1500)]
    symbol = first.inline_guide_symbols[0]
    assert symbol.kind == "bitmap"
    assert symbol.bitmap_before_path == str(tmp_path / "lead.png")
    assert symbol.bitmap_zoom_percent == 120
    assert symbol.bitmap_no_decor is True
    assert symbol.bitmap_margin_right_px == 7
    assert symbol.bitmap_margin_bottom_px == 20
    # 歌手延续行（正文无标签）不插头像
    assert track.lines[1].singer_label == "A"
    assert track.lines[1].guide_symbol is None
    assert track.lines[1].inline_guide_symbols == {}


@pytest.mark.parametrize(
    ("margin", "expected"),
    [("-80", -80), ("-80.0", -80), ("+80.00", 80), ("0.0", 0),
     ("-80.5", 0), ("NaN", 0), ("Infinity", 0), ("1e2", 0), ("bad", 0)],
)
def test_load_lrc_emoji_integral_decimal_margins(tmp_path, margin, expected):
    lrc = tmp_path / "avatars.lrc"
    lrc.write_text(
        "【美鈴】[00:01:00]歌[00:02:00]\n"
        "【手毬;星南;美鈴】[00:03:00]詞[00:04:00]\n\n"
        + "\n".join(
            f"@Emoji={trigger},avatar.png,,Zoom=80%,NoDecor,"
            f"MarginLeft={margin},MarginRight=-999,MarginBottom={margin}"
            for trigger in ("【美鈴】", "【手毬;星南;美鈴】")
        ),
        encoding="utf-8",
    )
    (tmp_path / "avatar.png").write_bytes(b"fake")

    track = load_nicokara_lrc(lrc)

    for line in track.lines:
        symbol = line.inline_guide_symbols[0]
        assert symbol.bitmap_margin_left_px == expected
        assert symbol.bitmap_margin_bottom_px == expected
        assert symbol.bitmap_margin_right_px == -999
        assert symbol.bitmap_zoom_percent == 80
        assert symbol.bitmap_no_decor is True


def test_load_lrc_color_separation_placeholder_emoji_tag(tmp_path):
    """SUG 分色标签设置助手的无图标分色：透明 1x1 + Zoom=1 + 负 MarginRight。

    标签原位替换为一个隐形图片；负余白把单元格 advance 钳到零宽
    （``vector_glyph_width`` 对负宽的既定口径，见 1080bbf），占位符不占
    横排空间、后续文字不右推。
    """
    lrc = tmp_path / "demo.lrc"
    lrc.write_text(
        "【太郎】[00:01:00]あ[00:02:00]い[00:03:00]\n"
        "\n"
        "@Emoji=【太郎】,透明画像1x1.png,,Zoom=1,NoDecor,MarginRight=-170\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)

    line = track.lines[0]
    assert line.guide_symbol is None
    assert [c.text for c in line.chars] == ["【太郎】", "あ", "い"]
    symbol = line.inline_guide_symbols[0]
    assert symbol.bitmap_zoom_percent == 1
    assert symbol.bitmap_no_decor is True
    assert symbol.bitmap_margin_right_px == -170

    style = Style(font_family="Arial", font_size_px=64)
    # 图片缺失时内容宽回退 1px：1 + 0 + (-170) 为负，advance 钳到零宽
    assert vector_glyph_width(symbol, style) == 0


def test_load_lrc_applies_single_visible_emoji_token_inline(tmp_path):
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "note.png").write_bytes(b"fake")
    lrc.write_text(
        "[00:01:00]♪[00:01:50]a[00:02:00]\n"
        "\n"
        "@Emoji=♪,note.png,,NoDecor\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)

    symbol = track.lines[0].inline_guide_symbols[0]
    assert symbol.kind == "bitmap"
    assert symbol.bitmap_before_path == str(tmp_path / "note.png")


def test_load_lrc_replaces_every_inline_emoji_role_tag(tmp_path):
    """一行内多个 ``@Emoji`` 触发标签：每个出现都原位替换，没有角色名特判。"""
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "a.png").write_bytes(b"fake")
    (tmp_path / "b.png").write_bytes(b"fake")
    lrc.write_text(
        # SUG 导出器把标签写在后继字符时间戳之后：[ts]【B】い
        "【A】[00:01:00]あ[00:02:00]【B】い[00:03:00]\n"
        "\n"
        "@Emoji=【A】,a.png,,NoDecor\n"
        "@Emoji=【B】,b.png,,NoDecor\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)
    line = track.lines[0]

    # 两个标签都在原位置换为头像字符；原有字符的起点一个不变，不占行前槽位。
    assert line.singer_label == "A"
    assert line.guide_symbol is None
    assert [(c.text, c.start_ms, c.role_label) for c in line.chars] == [
        ("【A】", 1000, "A"),
        ("あ", 1000, "A"),
        ("【B】", 2000, "B"),
        ("い", 2000, "B"),
    ]
    assert set(line.inline_guide_symbols) == {0, 2}
    assert line.inline_guide_symbols[0].name == "N3 Emoji 【A】"
    assert line.inline_guide_symbols[0].bitmap_before_path == str(tmp_path / "a.png")
    assert line.inline_guide_symbols[2].name == "N3 Emoji 【B】"
    assert line.inline_guide_symbols[2].bitmap_before_path == str(tmp_path / "b.png")


def test_load_lrc_replaces_repeated_singer_tag_occurrences_inline(tmp_path):
    """同一歌手标签行内重复（force_singer_tag）：每个出现都逐个原位替换。"""
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "a.png").write_bytes(b"fake")
    lrc.write_text(
        "【A】[00:01:00]あ[00:02:00]【A】い[00:03:00]【A】う[00:04:00]\n"
        "\n"
        "@Emoji=【A】,a.png,,NoDecor\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)
    line = track.lines[0]

    assert line.guide_symbol is None
    assert [c.text for c in line.chars] == ["【A】", "あ", "【A】", "い", "【A】", "う"]
    assert set(line.inline_guide_symbols) == {0, 2, 4}
    assert all(
        s.bitmap_before_path == str(tmp_path / "a.png")
        for s in line.inline_guide_symbols.values()
    )


def test_load_lrc_standalone_emoji_tag_chant_line_becomes_avatar_chars(tmp_path):
    """间奏应援行：整行只有 ``[ts]【朵】`` 标签时不再被解析成空行。

    每个标签按自带时间戳变成头像字符，拿到 [ts_i, ts_{i+1}] 的独立
    wipe 窗口（后继无正文字符，起点不能再取后继字符）。
    """
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "透明图像.png").write_bytes(b"fake")
    (tmp_path / "chieru.png").write_bytes(b"fake")
    lrc.write_text(
        "[00:14:12]【朵】[00:15:12]【朵】[00:16:12]【朵】[00:17:12]【朵】[00:18:12]\n"
        "\n"
        "@Offset=-100\n"
        "@Emoji=【朵】,透明图像.png,chieru.png,zoom=100,NoDecor,Marginright=0\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)
    line = track.lines[0]

    assert line.chars
    assert [(c.text, c.start_ms) for c in line.chars] == [
        ("【朵】", 14_120),
        ("【朵】", 15_120),
        ("【朵】", 16_120),
        ("【朵】", 17_120),
    ]
    assert line.end_ms == 18_120
    assert set(line.inline_guide_symbols) == {0, 1, 2, 3}
    assert line.inline_guide_symbols[1].bitmap_after_path == str(tmp_path / "chieru.png")


def test_load_lrc_visible_emoji_trigger_replaces_every_occurrence(tmp_path):
    """可见触发字符（如 ``@Emoji=朵``）一行内多次出现：每个都原位替换为头像，
    不能只替换第一个。"""
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "透明图像.png").write_bytes(b"fake")
    (tmp_path / "chieru.png").write_bytes(b"fake")
    lrc.write_text(
        "[00:14:12]朵[00:15:12]朵[00:16:12]朵[00:17:12]朵[00:18:12]\n"
        "\n"
        "@Emoji=朵,透明图像.png,chieru.png,zoom=100,NoDecor,Marginright=0\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)
    line = track.lines[0]

    # 打轴时间保持不变，四个字符全部换成头像。
    assert [c.start_ms for c in line.chars] == [14_120, 15_120, 16_120, 17_120]
    assert set(line.inline_guide_symbols) == {0, 1, 2, 3}
    assert all(
        s.bitmap_after_path == str(tmp_path / "chieru.png")
        for s in line.inline_guide_symbols.values()
    )


def test_load_lrc_inline_emoji_tag_at_line_end_uses_line_end(tmp_path):
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "a.png").write_bytes(b"fake")
    (tmp_path / "b.png").write_bytes(b"fake")
    lrc.write_text(
        "【A】[00:01:00]あ[00:02:00]い[00:03:00]【B】\n"
        "\n"
        "@Emoji=【A】,a.png,,NoDecor\n"
        "@Emoji=【B】,b.png,,NoDecor\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)
    line = track.lines[0]

    assert [(c.text, c.start_ms) for c in line.chars] == [
        ("【A】", 1000),
        ("あ", 1000),
        ("い", 2000),
        ("【B】", 3000),
    ]
    assert set(line.inline_guide_symbols) == {0, 3}


def test_load_lrc_inline_emoji_tag_shifts_ruby_targets(tmp_path):
    """标签位置插入头像后，其后的注音目标区间必须平移，不能落到头像字符上。"""
    lrc = tmp_path / "ruby.lrc"
    (tmp_path / "a.png").write_bytes(b"fake")
    (tmp_path / "b.png").write_bytes(b"fake")
    lrc.write_text(
        "【A】[00:01:00]あ[00:02:00]【B】い[00:03:00]\n"
        "\n"
        "@Emoji=【A】,a.png,,NoDecor\n"
        "@Emoji=【B】,b.png,,NoDecor\n"
        "@Ruby1=い,い\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)

    assert [c.text for c in track.lines[0].chars] == ["【A】", "あ", "【B】", "い"]
    ruby = track.rubies[0]
    assert ruby.target_char_start == 3
    assert ruby.target_char_end == 4


def test_longer_ruby_base_wins_and_blocks_the_shorter_entry():
    """``呼吸`` claims both characters, so ``呼``'s own reading cannot join it.

    N3 sorts entries by base length descending and skips any shorter candidate
    once a longer one matched, then jumps past the whole group.  Searching the
    line per entry instead let both annotations resolve onto 呼 and drew
    「よ」「い」「き」 side by side above 呼吸.  ``呼`` must still win where it
    stands alone.
    """

    text = (
        "[00:01:00]呼[00:01:20]ん[00:01:40]で[00:02:00]\n"
        "[00:03:00]呼吸[00:03:40]も[00:04:00]\n"
        "\n"
        "@Ruby1=呼,よ\n"
        "@Ruby2=呼吸,い[00:00:17]き\n"
    )

    track = parse_nicokara_lrc(text)

    assert [
        (
            ruby.kanji,
            ruby.reading,
            ruby.target_char_start,
            ruby.target_char_end,
        )
        for ruby in track.rubies
    ] == [
        ("呼", "よ", 0, 1),
        ("呼吸", "いき", 0, 2),
    ]
    assert track.rubies[0].pos_start_ms == 1_000
    assert track.rubies[1].pos_start_ms == 3_000


def test_repeated_ruby_base_in_one_line_gets_one_annotation_each():
    """Every repeat of a base text owns its own annotation and character range.

    A single entry used to resolve to one occurrence only, so a line built from
    the same pair over and over stacked all of its readings on the first match.
    """

    text = (
        "[00:01:00]ケ[00:01:20]ロ[00:01:40]ケ[00:01:60]ロ[00:02:00]\n"
        "\n"
        "@Ruby1=ケ,け\n"
        "@Ruby2=ロ,ろ\n"
    )

    track = parse_nicokara_lrc(text)

    assert sorted(
        (ruby.target_char_start, ruby.reading) for ruby in track.rubies
    ) == [(0, "け"), (1, "ろ"), (2, "け"), (3, "ろ")]


def _cmon_line(first_word: str = "C'mon", twins: int = 4) -> str:
    words = first_word + "C'mon" * 3
    entries = "".join(
        f"@Ruby{index + 1}=C'mon,カモン,[00:01:00],[00:02:00]\n"
        for index in range(twins)
    )
    return f"[00:01:00]{words}[00:02:00]\n\n{entries}"


def test_identical_ruby_twins_each_claim_one_repeat():
    """SUG writes one identical ``@RubyN`` per repeat; each twin takes one.

    N3's tie rule alone kept choosing the first twin, so the other three stayed
    unmatched, fell back to text search and stacked on the first ``C'mon``;
    the upper-ruby push then opened a large gap before that word.
    """

    track = parse_nicokara_lrc(_cmon_line())

    assert [
        (ruby.target_line_index, ruby.target_char_start, ruby.target_char_end)
        for ruby in track.rubies
    ] == [(0, 0, 5), (0, 5, 10), (0, 10, 15), (0, 15, 20)]


def test_leftover_identical_twin_is_not_stacked_by_text_search():
    """A twin beyond the repeats must not fall back onto the first case match.

    With the first word lowercased only three ``C'mon`` remain; the fourth
    twin used to resolve by case-sensitive search onto the second word and
    push it away from ``c'mon``.
    """

    track = parse_nicokara_lrc(_cmon_line("c'mon"))
    line = track.lines[0]
    intervals = compute_char_intervals(line)

    assert [ruby.target_char_start for ruby in track.rubies] == [5, 10, 15]
    assert [
        ruby_target_indices(ruby, line, intervals)[0]
        for ruby in active_rubies_for_line(track.rubies, line)
    ] == [5, 10, 15]


def test_tied_rubies_with_different_readings_keep_n3_first_match():
    """Only true twins are consumed in turn; differing readings keep N3 order."""

    text = (
        "[00:01:00]ケ[00:01:20]ケ[00:01:40]\n"
        "\n"
        "@Ruby1=ケ,け,[00:01:00],[00:01:40]\n"
        "@Ruby2=ケ,げ,[00:01:00],[00:01:40]\n"
    )

    track = parse_nicokara_lrc(text)

    assert [
        (ruby.reading, ruby.target_char_start) for ruby in track.rubies
    ] == [("け", 0), ("け", 1), ("げ", None)]


def test_untimed_trailing_space_dropped_like_sug_nicokara_export():
    # SUG 导出 nicokara .lrc 会过滤行末无时间戳空格；解析侧对称过滤。
    track = parse_nicokara_lrc("[00:01:00]あ[00:01:50]い \n")

    line = track.lines[0]
    assert [ch.text for ch in line.chars] == ["あ", "い"]
    assert line.chars[-1].source_span_count == 1


def test_trailing_space_kept_when_boundary_timestamp_follows():
    # 空格后跟结束时间戳（explicit_end）说明该空格有边界锚，不过滤。
    track = parse_nicokara_lrc("[00:01:00]あ [00:01:50]\n")

    assert [ch.text for ch in track.lines[0].chars] == ["あ", " "]
    assert track.lines[0].chars[-1].explicit_end


def test_leading_untimed_space_preserved():
    # 只过滤行末；行首无时间戳空格仍按"与后一字共享时间"保留。
    track = parse_nicokara_lrc(" [00:01:00]あ[00:01:50]\n")

    assert [ch.text for ch in track.lines[0].chars] == [" ", "あ"]


# ---------------------------------------------------------------------------
# 【xxx】演唱者标签的文本保留（无 @Emoji 触发无条件保留；开关只管 @Emoji 标签）
# ---------------------------------------------------------------------------


def test_singer_tag_without_emoji_trigger_is_kept_as_text_by_default():
    track = parse_nicokara_lrc(
        "[00:01:00]あ[00:01:50]い[00:02:00]\n【B】[00:03:00]う[00:03:50]\n"
    )

    assert [c.text for c in track.lines[0].chars] == ["あ", "い"]
    kept = track.lines[1]
    assert [c.text for c in kept.chars] == ["【", "B", "】", "う"]
    # 角色切换始终生效：标签文本与后续字符都归属新角色
    assert [c.role_label for c in kept.chars] == ["B", "B", "B", "B"]
    assert all(c.role_label is None for c in track.lines[0].chars)
    assert kept.singer_label == "B"


def test_singer_tag_midline_is_kept_as_text_and_switches_role():
    track = parse_nicokara_lrc("[00:01:00]あ【B】[00:01:50]い[00:02:00]\n")

    chars = track.lines[0].chars
    assert [c.text for c in chars] == ["あ", "【", "B", "】", "い"]
    assert chars[0].role_label is None
    assert [c.role_label for c in chars[1:]] == ["B", "B", "B", "B"]


def test_singer_tag_standalone_line_is_kept_as_text(tmp_path):
    lrc = tmp_path / "demo.lrc"
    lrc.write_text("[00:01:00]【朵】[00:02:00]\n", encoding="utf-8")

    track = load_nicokara_lrc(lrc)

    line = track.lines[0]
    assert [c.text for c in line.chars] == ["【", "朵", "】"]
    assert all(c.role_label == "朵" for c in line.chars)


def test_emoji_triggered_tag_replaced_by_avatar_by_default(tmp_path):
    """默认（开关关）：带 @Emoji 触发的标签走头像替换，文本不保留；
    无触发的标签保留原文、不插头像。"""
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "a.png").write_bytes(b"fake")
    lrc.write_text(
        "【A】[00:01:00]●[00:01:50]\n"
        "【B】[00:02:00]こ[00:02:50]\n"
        "\n"
        "@Emoji=【A】,a.png,,NoDecor\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)

    first = track.lines[0]
    assert [c.text for c in first.chars] == ["【A】", "●"]
    assert first.inline_guide_symbols[0].kind == "bitmap"
    second = track.lines[1]
    assert [c.text for c in second.chars] == ["【", "B", "】", "こ"]
    assert second.inline_guide_symbols == {}


def test_keep_singer_label_text_also_keeps_emoji_triggered_tags(tmp_path):
    """开关开启后，@Emoji 触发的【xxx】标签也保留文本，不再替换为头像。"""
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "a.png").write_bytes(b"fake")
    lrc.write_text(
        "【A】[00:01:00]●[00:01:50]\n"
        "\n"
        "@Emoji=【A】,a.png,,NoDecor\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc, keep_singer_label_text=True)

    first = track.lines[0]
    assert [c.text for c in first.chars] == ["【", "A", "】", "●"]
    assert first.inline_guide_symbols == {}
    assert all(c.role_label == "A" for c in first.chars)


def test_keep_singer_label_text_keeps_visible_emoji_trigger_replacement(tmp_path):
    """可见字符触发（@Emoji=♪）不受开关影响，仍原位替换。"""
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "note.png").write_bytes(b"fake")
    lrc.write_text(
        "[00:01:00]♪[00:01:50]a[00:02:00]\n"
        "\n"
        "@Emoji=♪,note.png,,NoDecor\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc, keep_singer_label_text=True)

    line = track.lines[0]
    assert [c.text for c in line.chars] == ["♪", "a"]
    assert line.inline_guide_symbols[0].kind == "bitmap"


def test_kept_singer_tag_keeps_avatar_index_aligned(tmp_path):
    """保留标签产出可见字符后，行内头像插入下标仍与 line.chars 对齐。"""
    lrc = tmp_path / "demo.lrc"
    (tmp_path / "a.png").write_bytes(b"fake")
    lrc.write_text(
        "[00:01:00]【B】[00:01:50]あ[00:02:00]【A】[00:02:50]い[00:03:00]\n"
        "\n"
        "@Emoji=【A】,a.png,,NoDecor\n",
        encoding="utf-8",
    )

    track = load_nicokara_lrc(lrc)

    chars = track.lines[0].chars
    texts = [c.text for c in chars]
    # B 标签保留为 3 个可见字符；A 标签按头像路径插入为 1 个合成字符
    assert texts == ["【", "B", "】", "あ", "【A】", "い"]
    assert track.lines[0].inline_guide_symbols[4].kind == "bitmap"


# ---------------------------------------------------------------------------
# 组合浊点（分解形 U+3099 / U+309A，issue #14）
# ---------------------------------------------------------------------------


def test_combining_dakuten_in_same_token_composes_to_precomposed():
    text = "[00:01:00]て\u3099[00:02:00]こ[00:02:50]\n"
    track = parse_nicokara_lrc(text)

    assert [c.text for c in track.lines[0].chars] == ["で", "こ"]
    assert [c.start_ms for c in track.lines[0].chars] == [1000, 2000]


def test_combining_dakuten_after_own_timestamp_merges_into_base():
    text = "[00:01:00]て[00:01:50]\u3099[00:02:00]こ[00:02:50]\n"
    track = parse_nicokara_lrc(text)
    line = track.lines[0]

    # 浊点自己的时间戳（1500）被并入基字：整个 mora 以基字起点演唱。
    assert [c.text for c in line.chars] == ["で", "こ"]
    assert [c.start_ms for c in line.chars] == [1000, 2000]
    assert line.end_ms == 2500


def test_combining_handakuten_composes_across_timestamp():
    text = "[00:01:00]は[00:01:50]\u309A[00:02:00]\n"
    track = parse_nicokara_lrc(text)

    assert [c.text for c in track.lines[0].chars] == ["ぱ"]
    assert track.lines[0].end_ms == 2000


def test_merged_dakuten_line_layout_matches_precomposed():
    from krok_helper.subtitle_render.engine.text.layout import build_text_layout

    decomposed = parse_nicokara_lrc("[00:01:00]て[00:01:50]\u3099[00:02:00]\n")
    precomposed = parse_nicokara_lrc("[00:01:00]で[00:02:00]\n")
    style = Style()

    merged_layout = build_text_layout(
        decomposed.lines[0], style, x0=0, baseline_y=100, inline_styles=False
    )
    plain_layout = build_text_layout(
        precomposed.lines[0], style, x0=0, baseline_y=100, inline_styles=False
    )

    assert [g.text for g in merged_layout.glyphs] == ["で"]
    assert merged_layout.total_width == plain_layout.total_width


def test_ruby_kanji_decomposed_form_resolves_onto_composed_cell():
    text = (
        "[00:01:00]て\u3099[00:02:00]\n"
        "@Ruby1=て\u3099,で,[00:01:00],[00:02:00]\n"
    )
    track = parse_nicokara_lrc(text)

    assert len(track.rubies) == 1
    ruby = track.rubies[0]
    assert ruby.kanji == "で"
    assert (ruby.target_char_start, ruby.target_char_end) == (0, 1)
