"""Adapt SUG's KRA import semantics to the renderer's timing model."""

from __future__ import annotations

from pathlib import Path

from strange_uta_game.backend.application.project_import_service import ProjectImportService
from strange_uta_game.backend.domain import Project

from krok_helper.subtitle_render.domain.timing import TimingTrack
from krok_helper.subtitle_render.sources.sug import timing_track_from_sug_project


def load_kra_timing_track(path: str | Path) -> TimingTrack:
    """Read KRA through SUG without exporting any intermediate files."""
    source_path = Path(path)
    project = Project()
    project.sentences = ProjectImportService.load_lyrics_from_file(
        str(source_path), project.singers[0].id
    )
    # KRA timestamps already include the exporting application's compensation.
    return timing_track_from_sug_project(
        project, software_compensation_ms=0, base_dir=source_path.parent
    )
