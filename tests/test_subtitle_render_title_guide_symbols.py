"""标题条目图片导唱符（行前导唱符 + 逐字符替换）的回归测试。

标题永不走字：位图导唱符恒取「走字前」一侧图片；GPU sidecar 尚无对应
实现，检测到启用条目带导唱符时必须整帧回退 Painter。
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication

from krok_helper.subtitle_render.domain.models import (
    Style,
    TitleOverlay,
    assign_role_to_title_rows,
    migrate_title_guide_symbols,
    normalize_title_guide_symbols,
    style_from_dict,
    style_to_dict,
    title_overlay_from_dict,
    title_overlay_to_dict,
)
from krok_helper.subtitle_render.domain.timing import (
    GuideSymbol,
    TimingChar,
    TimingLine,
    TimingTrack,
    TimingTrackMeta,
)
from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir
from krok_helper.subtitle_render.engine.style.title_semantics import (
    drop_hidden_title_rows,
    resolve_title_text,
    title_available_tags,
    title_template_rows,
)
from krok_helper.subtitle_render.frontend.editor.lyrics_list import (
    LyricsPanel,
    _line_content_text,
)
from krok_helper.subtitle_render.settings.property_controllers import (
    TitleOverlaysController,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _title_track() -> TimingTrack:
    line = TimingLine(
        chars=[TimingChar(text="あ", start_ms=2000), TimingChar(text="い", start_ms=2500)],
        end_ms=30000,
    )
    return TimingTrack(meta=TimingTrackMeta(title="曲名", artist="歌手"), lines=[line])


def _color_png(path, color: str, size: int = 10) -> str:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(color))
    assert image.save(str(path))
    return str(path)


def _bitmap_symbol(before: str | None, after: str | None = None, **kwargs) -> GuideSymbol:
    return GuideSymbol(
        kind="bitmap",
        bitmap_before_path=before,
        bitmap_after_path=after,
        **kwargs,
    )


def _plain_style(**title_kwargs) -> Style:
    """清空配色方案 + 悬空布局引用：让 TitleOverlay 自身字段生效。"""
    return Style(
        custom_style_schemes={},
        title_overlays=[TitleOverlay(enabled=True, layout_index=None, **title_kwargs)],
    )


# ---------------------------------------------------------------------------
# 域模型：归一化 / 迁移 / 序列化
# ---------------------------------------------------------------------------


def test_normalize_title_guide_symbols_drops_out_of_range_entries():
    symbol = _bitmap_symbol("a.png")
    rows, inline = normalize_title_guide_symbols(
        "AB\ncd",
        {1: symbol, 7: symbol, "x": symbol},
        {(0, 1): symbol, (0, 9): symbol, (5, 0): symbol, (1, 2): symbol},
    )
    assert rows == {1: symbol}
    assert inline == {(0, 1): symbol}


def test_migrate_title_guide_symbols_keeps_surviving_chars():
    row_symbol = _bitmap_symbol("row.png")
    inline_a = _bitmap_symbol("a.png")
    inline_b = _bitmap_symbol("b.png")
    rows, inline = migrate_title_guide_symbols(
        "AB\ncd",
        {1: row_symbol},
        {(0, 1): inline_a, (1, 0): inline_b},
        "AXB\ncd",
    )
    # "AB" → "AXB"：B 的图片跟到新下标 2；第二行原样保留，行前符号跟着行走。
    assert rows == {1: row_symbol}
    assert inline == {(0, 2): inline_a, (1, 0): inline_b}

    same_rows, same_inline = migrate_title_guide_symbols(
        "AB", {}, {(0, 0): inline_a}, "AB"
    )
    assert same_rows == {} and same_inline == {(0, 0): inline_a}


def test_title_guide_symbols_roundtrip_through_style_dict(tmp_path):
    before = _color_png(tmp_path / "before.png", "#FF0000")
    after = _color_png(tmp_path / "after.png", "#00FF00")
    row_symbol = replace(_bitmap_symbol(before, after), count=2)
    inline_symbol = _bitmap_symbol(before)
    title = TitleOverlay(
        text_template="AB\ncd",
        guide_symbols={1: row_symbol},
        inline_guide_symbols={(0, 1): inline_symbol, (1, 1): inline_symbol},
    )
    restored = title_overlay_from_dict(title_overlay_to_dict(title))
    assert restored.guide_symbols == {1: row_symbol}
    assert restored.inline_guide_symbols == {(0, 1): inline_symbol, (1, 1): inline_symbol}

    style = style_from_dict(style_to_dict(Style(title_overlays=[title])))
    assert style.title_overlays[0].guide_symbols == {1: row_symbol}
    assert style.title_overlays[0].inline_guide_symbols == {
        (0, 1): inline_symbol,
        (1, 1): inline_symbol,
    }


def test_title_controller_migrates_guide_symbols_on_text_edit(tmp_path):
    symbol = _bitmap_symbol(_color_png(tmp_path / "x.png", "#FF0000"))
    controller = TitleOverlaysController()
    style = Style(
        title_overlays=[
            TitleOverlay(
                text_template="AB",
                guide_symbols={0: symbol},
                inline_guide_symbols={(0, 1): symbol},
            )
        ]
    )
    updated = controller.update(style, 0, {"text_template": "A B"})
    title = updated.title_overlays[0]
    assert title.guide_symbols == {0: symbol}
    assert title.inline_guide_symbols == {(0, 2): symbol}


# ---------------------------------------------------------------------------
# GPU 回退
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 布局与绘制
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 歌词列表（标题模式）
# ---------------------------------------------------------------------------


def test_lyrics_list_title_mode_carries_guide_symbols(qapp, tmp_path):
    symbol = _bitmap_symbol(_color_png(tmp_path / "x.png", "#FF0000"))
    prefix = replace(symbol, count=1)
    panel = LyricsPanel()
    try:
        panel.set_title(
            TitleOverlay(
                text_template="AB",
                guide_symbols={0: prefix},
                inline_guide_symbols={(0, 1): symbol},
            )
        )
        line = panel._track.lines[0]
        assert line.guide_symbol == prefix
        assert line.inline_guide_symbols == {1: symbol}
        # 内容列预览与歌词同口径：被替换的字符显示 ◆ 占位。
        assert _line_content_text(line) == "A◆"
    finally:
        panel.deleteLater()


# ---------------------------------------------------------------------------
# 组合记号（分解形浊点 U+3099/U+309A，issue #14）：标题单元格基
# ---------------------------------------------------------------------------


def test_title_line_units_composes_combining_marks():
    from krok_helper.subtitle_render.domain.models import title_line_units

    assert title_line_units("テ\u3099く\u3099れ") == ["デ", "ぐ", "れ"]
    assert title_line_units("は\u309A") == ["ぱ"]
    # 无合成形的组合保持分解但同格渲染
    assert title_line_units("な\u3099こ") == ["な\u3099", "こ"]
    assert title_line_units("で") == ["で"]


def test_title_char_role_labels_align_to_units_with_legacy_basis():
    from krok_helper.subtitle_render.domain.models import (
        normalize_title_char_role_labels,
    )

    # 旧码点基（3 条）→ 单元格基取首码点标签
    assert normalize_title_char_role_labels(
        "て\u3099こ", [["主唱", "副唱", "主唱"]]
    ) == [["主唱", "主唱"]]
    # 新单元格基直接对上
    assert normalize_title_char_role_labels(
        "て\u3099こ", [["主唱", "主唱"]]
    ) == [["主唱", "主唱"]]
    # 整行统一角色与字符数无关
    assert normalize_title_char_role_labels(
        "て\u3099こ", [["副唱"] * 3]
    ) == [["副唱", "副唱"]]


def test_title_guide_symbols_keys_validate_on_unit_basis():
    symbol = _bitmap_symbol("a.png")
    # 单元格基键原样保留；旧码点基越界键丢弃（可在逐字编辑器重挂）
    _rows, inline = normalize_title_guide_symbols(
        "て\u3099こ", None, {(0, 1): symbol, (0, 2): symbol}
    )
    assert inline == {(0, 1): symbol}


def test_title_role_labels_migrate_on_unit_basis():
    from krok_helper.subtitle_render.domain.models import (
        migrate_title_char_role_labels,
    )

    # 混排角色按单元格对位：浊点格并入「で」，新字符ま回到默认
    assert migrate_title_char_role_labels(
        "て\u3099こ", [["主唱", "副唱"]], "て\u3099こま"
    ) == [["主唱", "副唱", None]]


def test_title_guide_symbols_migrate_on_unit_basis():
    inline_a = _bitmap_symbol("a.png")
    rows, inline = migrate_title_guide_symbols(
        "て\u3099こ",
        None,
        {(0, 1): inline_a},
        "まて\u3099こ",
    )
    # 前插一个字符：こ 上的图片跟到单元格下标 2
    assert inline == {(0, 2): inline_a}


def test_resolve_title_text_composes_metadata_combining_marks():
    track = _title_track()
    track.meta = TimingTrackMeta(title="テ\u3099スト", artist="う\u3099")
    title = TitleOverlay(enabled=True, text_template="{title} / {artist}")
    text = resolve_title_text(title, track)
    assert "デ" in text and "ゔ" in text


def test_title_preserves_literal_punctuation():
    text = "輝く世界の魔法 –Magical Step Forward Remix–\n~Ver.~"
    assert resolve_title_text(TitleOverlay(text_template=text), TimingTrack()) == text


def test_default_title_without_artist_keeps_the_song_name():
    track = TimingTrack(meta=TimingTrackMeta(title="–Remix–"))
    assert resolve_title_text(TitleOverlay(), track) == "–Remix–"


@pytest.mark.parametrize(
    "song, artist, album, expected",
    [
        ("A", "B", "C", "A - B - C"),
        (None, "B", "C", "B - C"),
        ("A", None, "C", "A - C"),
        ("A", "B", None, "A - B"),
        (None, None, "C", "C"),
        ("A", None, None, "A"),
        (None, "B", None, "B"),
        (None, None, None, ""),
    ],
)
def test_title_joins_only_populated_fields(song, artist, album, expected):
    track = TimingTrack(meta=TimingTrackMeta(title=song, artist=artist, album=album))
    title = TitleOverlay(text_template="{title} - {artist} - {album}")
    assert resolve_title_text(title, track) == expected


def test_title_keeps_the_separator_before_the_next_value_on_each_line():
    track = TimingTrack(meta=TimingTrackMeta(title="曲名", album="专辑"))
    title = TitleOverlay(text_template="~{title} / {artist} ・ {album}~\n{artist} | {title}")
    assert resolve_title_text(title, track) == "~曲名 ・ 专辑~\n曲名"


def test_title_distinguishes_empty_custom_tags_from_unknown_tags():
    track = TimingTrack(meta=TimingTrackMeta(custom=["@Band=乐队", "@Vocal="]))
    title = TitleOverlay(text_template="{band} / {Vocal}\n{Unknown}（{vocal}）")
    assert resolve_title_text(title, track) == "乐队\n{Unknown}（）"
    assert title_available_tags(track) == [("Band", "乐队")]


@pytest.mark.parametrize(
    "text",
    ["  A  B  ", "\u3000\u3000曲名\n歌手\u3000", "\n\n曲名\n\n歌手\n\n", " \n曲名\n\u3000"],
)
def test_title_keeps_authored_outer_whitespace(text):
    assert resolve_title_text(TitleOverlay(text_template=text), _title_track()) == text


@pytest.mark.parametrize(
    "template, expected",
    [
        ("\n\u3000{title}  \n", "\n\u3000曲名  \n"),
        # 空标签与文字之间的空白去掉，外侧手写的空白保留。
        ("\u3000作词 {vocal}", "\u3000作词"),
        ("\u3000{vocal} 作曲", "\u3000作曲"),
        ("{title} {vocal}\u3000", "曲名\u3000"),
        ("{title}\n\n{vocal}", "曲名"),
        ("\n{vocal}\n\n{title}\n", "\n曲名\n"),
        ("{title}\n{vocal}\n{artist}", "曲名\n\n歌手"),
        # 没有可见文字时按空标题处理。
        (" \n{vocal}\n\u3000", ""),
    ],
)
def test_title_cleans_only_blanks_left_by_empty_tags(template, expected):
    track = _title_track()
    track.meta = replace(track.meta, custom=["@Vocal="])
    assert resolve_title_text(TitleOverlay(text_template=template), track) == expected


def test_title_control_characters_become_spaces():
    """渲染器拒绝控制字符；粘贴进来的制表符不能让整个画面报错。"""
    title = TitleOverlay(text_template="\tA\tB\r\nC")
    assert resolve_title_text(title, _title_track()) == " A B \nC"


def test_title_outer_whitespace_keeps_roles_and_guides_aligned():
    symbol = _bitmap_symbol("a.png")
    title = TitleOverlay(
        enabled=True,
        text_template="\n  AB\nC",
        char_role_labels=[[], [None, None, "主唱", "副唱"], ["副唱"]],
        guide_symbols={1: symbol},
        inline_guide_symbols={(1, 3): symbol},
    )
    ir = title_to_ir(_title_track(), Style(), overlay=title, duration_ms=60000)
    assert ir["text"] == "\n  AB\nC"
    assert ir["resolved_role_labels"] == [[], [None, None, "主唱", "副唱"], ["副唱"]]
    assert [row for row, _ in ir["guide_symbols"]] == [1]
    assert [(row, index) for row, index, _ in ir["inline_guide_symbols"]] == [(1, 3)]


def test_hidden_empty_tag_rows_do_not_shift_roles_and_guides():
    """歌手为空时第一行不显示，曲名仍用自己那一行的角色和导唱符。"""
    track = TimingTrack(meta=TimingTrackMeta(title="曲名"), lines=_title_track().lines)
    hidden, shown = _bitmap_symbol("a.png", count=2), _bitmap_symbol("a.png", count=3)
    title = TitleOverlay(
        enabled=True,
        text_template="\n{artist}\n\n{title}\nAB\n{album}",
        char_role_labels=[[], ["红"] * 8, [], ["蓝"] * 7, [None, "绿"], ["红"] * 7],
        guide_symbols={1: hidden, 3: shown, 5: hidden},
        inline_guide_symbols={(1, 0): hidden, (4, 1): shown},
    )
    assert title_template_rows(title, track) == [0, 3, 4]

    ir = title_to_ir(track, Style(), overlay=title, duration_ms=60000)
    assert ir["text"] == "\n曲名\nAB"
    assert ir["resolved_role_labels"] == [[], ["蓝", "蓝"], [None, "绿"]]
    assert [(row, guide["count"]) for row, guide in ir["guide_symbols"]] == [(1, 3)]
    assert [
        (row, index, guide["count"]) for row, index, guide in ir["inline_guide_symbols"]
    ] == [(2, 1, 3)]

    # 去掉隐藏行后再解析一次，结果不变；没有隐藏行时原样返回。
    trimmed = drop_hidden_title_rows(title, track)
    assert resolve_title_text(trimmed, track) == ir["text"]
    assert drop_hidden_title_rows(trimmed, track) is trimmed


def test_drop_hidden_title_rows_accepts_missing_role_rows():
    track = TimingTrack(meta=TimingTrackMeta(title="曲名"))
    title = TitleOverlay(text_template="{artist}\n{title}", char_role_labels=[["红"] * 8])
    trimmed = drop_hidden_title_rows(title, track)
    assert (trimmed.text_template, trimmed.char_role_labels) == ("{title}", [[]])


def test_title_list_rows_match_the_template_after_leading_blank_row(qapp):
    """列表按显示文字列行，选中的行号要能直接用来改模板里的同一行。"""
    title = TitleOverlay(enabled=True, text_template="\n曲名\n歌手")
    shown = resolve_title_text(title, _title_track())
    panel = LyricsPanel()
    panel.set_title(replace(title, text_template=shown))
    rows = ["".join(char.text for char in line.chars) for line in panel._track.lines]
    assert rows == ["", "曲名", "歌手"]
    assignment = assign_role_to_title_rows(title, [rows.index("曲名")], "主唱")
    assert assignment.title.char_role_labels == [[], ["主唱", "主唱"], [None, None]]
