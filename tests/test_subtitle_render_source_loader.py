"""Focused routing contracts for subtitle source loading."""

from __future__ import annotations

from pathlib import Path

from krok_helper.subtitle_render.sources import loader as loader_module
from krok_helper.subtitle_render.sources.loader import SubtitleSourceLoader
from krok_helper.subtitle_render.domain.timing import TimingTrack


def test_sug_file_and_editor_apply_the_same_singer_guides(tmp_path: Path) -> None:
    """从文件和打轴页加载同一首歌，导唱符都应跟随对应的演唱者和开唱时间。"""
    from PIL import Image
    from krok_helper.subtitle_render.engine.guide import render_line_with_guide_symbols
    from strange_uta_game.backend.domain import Character, Project, Sentence, Singer
    from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser

    project = Project(
        singers=[Singer(id=s, name=s, color="#123456", is_default=s == "A") for s in "AB"],
        sentences=[
            Sentence(singer_id=s, characters=[
                Character(char=word, singer_id=s, check_count=1, timestamps=[start],
                          sentence_end_ts=start + 500, is_sentence_end=True, is_line_end=True)
            ])
            for s, word, start in [("A", "甲", 1000), ("A", "乙", 2000), ("B", "丙", 3000)]
        ],
    )
    tags = {"custom": ["@Emoji=【A】,a.png", "@Emoji=【B】,b.png"]}
    path = tmp_path / "song.SUG"
    SugProjectParser.save(project, str(path), nicokara_tags=tags)
    a, b = str(tmp_path / "a.png"), str(tmp_path / "b.png")
    Image.new("RGB", (8, 8), "red").save(a)
    Image.new("RGB", (8, 8), "blue").save(b)

    for repeat in (False, True):
        from_file = SubtitleSourceLoader.load_file(
            path, software_compensation_ms=125, sug_singer_guide_each_line=repeat,
        )
        from_editor = SubtitleSourceLoader.load_sug_project(
            project, nicokara_tags=tags, base_dir=tmp_path,
            software_compensation_ms=125, singer_guide_each_line=repeat,
        )
        for track in (from_file, from_editor):
            lines = [render_line_with_guide_symbols(line) for line in track.lines]
            assert [
                [char.vector_glyph.bitmap_before_path if char.vector_glyph else char.text
                 for char in line.chars]
                for line in lines
            ] == [[a, "甲"], [a, "乙"] if repeat else ["乙"], [b, "丙"]]
            assert [line.chars[0].start_ms for line in lines] == [1125, 2125, 3125]


def test_subtitle_source_loader_routes_non_sug_as_lrc(
    monkeypatch,
    tmp_path: Path,
) -> None:
    expected = TimingTrack()
    calls: list[tuple] = []
    monkeypatch.setattr(
        loader_module,
        "load_nicokara_lrc",
        lambda *args, **kwargs: (calls.append((args, kwargs)), expected)[1],
    )

    result = SubtitleSourceLoader.load_file(tmp_path / "song.txt")

    assert result is expected
    assert calls == [((tmp_path / "song.txt",), {"keep_singer_label_text": False})]


def test_subtitle_source_loader_routes_lrc_with_keep_singer_label(
    monkeypatch,
    tmp_path: Path,
) -> None:
    expected = TimingTrack()
    calls: list[tuple] = []
    monkeypatch.setattr(
        loader_module,
        "load_nicokara_lrc",
        lambda *args, **kwargs: (calls.append((args, kwargs)), expected)[1],
    )

    result = SubtitleSourceLoader.load_file(
        tmp_path / "song.lrc", keep_singer_label_text=True
    )

    assert result is expected
    assert calls == [((tmp_path / "song.lrc",), {"keep_singer_label_text": True})]
