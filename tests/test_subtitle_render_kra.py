"""KRA import contracts against SUG's actual parser and exporter."""

from __future__ import annotations

import pytest
from strange_uta_game.backend.domain import Project, Sentence
from strange_uta_game.backend.infrastructure.exporters.lrc_exporter import KRAExporter

from krok_helper.subtitle_render.sources.loader import SubtitleSourceLoader


@pytest.mark.parametrize(
    "content, starts, end",
    [
        ("[00:01.00]<00:01.00>A<00:02.00>B<00:03.00>", [1000, 2000], 3000),
        ("[00:01.123]<00:01.123>A<00:02.456>B<00:03.789>", [1123, 2456], 3789),
        ("[00:01.00]A[00:02.00]B[00:03.00]", [1000, 2000], 3000),
        (
            "[offset:100]\n[00:01.00]<00:01.00>A<00:02.00>B<00:03.00>",
            [900, 1900],
            2900,
        ),
    ],
)
def test_kra_preserves_text_anchors_and_release(tmp_path, content, starts, end):
    path = tmp_path / "song.KRA"
    path.write_text(content, encoding="utf-8-sig")

    track = SubtitleSourceLoader.load_file(path, software_compensation_ms=875)

    assert len(track.lines) == 1
    assert [char.text for char in track.lines[0].chars] == ["A", "B"]
    assert [char.start_ms for char in track.lines[0].chars] == starts
    assert track.lines[0].end_ms == end
    assert track.meta.offset_ms == 0


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp932"])
def test_kra_uses_sug_encoding_support(tmp_path, encoding):
    path = tmp_path / "song.kra"
    path.write_bytes(
        "[00:01.00]<00:01.00>あ<00:02.00>い<00:03.00>".encode(encoding)
    )

    line = SubtitleSourceLoader.load_file(path).lines[0]

    assert [char.text for char in line.chars] == ["あ", "い"]
    assert [char.start_ms for char in line.chars] == [1000, 2000]
    assert line.end_ms == 3000


def test_kra_imports_actual_sug_export_without_reapplying_compensation(tmp_path):
    project = Project(global_offset_ms=125)
    sentence = Sentence.from_text("あい", project.singers[0].id)
    sentence.characters[0].add_timestamp(1000)
    last = sentence.characters[1]
    last.add_timestamp(2000)
    last.is_sentence_end = True
    last.sentence_end_ts = 3000
    for char in sentence.characters:
        char.set_offset(125)
    project.add_sentence(sentence)
    path = tmp_path / "export.kra"
    KRAExporter().export(project, str(path))

    line = SubtitleSourceLoader.load_file(path, software_compensation_ms=500).lines[0]

    assert [char.text for char in line.chars] == ["あ", "い"]
    # KRA's centisecond precision truncates the exported 125ms offset to 120ms.
    assert [char.start_ms for char in line.chars] == [1120, 2120]
    assert line.end_ms == 3120


def test_kra_repeated_line_tags_expand_to_separate_lines(tmp_path):
    path = tmp_path / "repeat.kra"
    path.write_text("[00:01.00][00:05.00]歌", encoding="utf-8")

    track = SubtitleSourceLoader.load_file(path)

    assert [line.chars[0].text for line in track.lines] == ["歌", "歌"]
    assert [line.chars[0].start_ms for line in track.lines] == [1000, 5000]
