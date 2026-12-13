"""Load Nicokara and LRC-style KRA into the renderer's timing model."""

from __future__ import annotations

from pathlib import Path

from strange_uta_game.backend.domain import Project
from strange_uta_game.backend.infrastructure.parsers.encoding import decode_lyric_bytes
from strange_uta_game.backend.infrastructure.parsers.lyric_parser import NicokaraParser

from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.sources.sug import timing_track_from_sug_project
from krok_helper.subtitle_render.sources.subtitles import timing_track_from_nicokara_text


def load_kra_timing_track(
    path: str | Path, *, keep_singer_label_text: bool = False
) -> TimingTrack:
    """Read either Nicokara KRA or ordinary/enhanced LRC-style KRA."""
    source_path = Path(path)
    text, _encoding = decode_lyric_bytes(source_path.read_bytes())
    if NicokaraParser.is_nicokara_format(text):
        return timing_track_from_nicokara_text(
            text,
            base_dir=source_path.parent,
            keep_singer_label_text=keep_singer_label_text,
        )
    # Importing SUG's application package also loads its exporters and AI
    # timing services. Only the LRC-style KRA path needs this parser.
    from strange_uta_game.backend.application.project_import_service import ProjectImportService

    project = Project()
    project.sentences = ProjectImportService.load_lyrics_from_file(
        str(source_path), project.singers[0].id
    )
    # KRA timestamps already include the exporting application's compensation.
    return timing_track_from_sug_project(
        project, software_compensation_ms=0, base_dir=source_path.parent
    )
