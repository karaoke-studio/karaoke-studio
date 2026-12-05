"""The migration reference is GPU-only, explicit and complete as an input inventory."""

import pytest

from scripts.subtitle_gpu_baseline.cases import build_cases
from scripts.subtitle_gpu_baseline.model import sequence_times, seek_order


@pytest.fixture(scope="module")
def cases(qapp, tmp_path_factory):
    return build_cases(tmp_path_factory.mktemp("subtitle-gpu-corpus"))


@pytest.mark.parametrize("fps,count", [(60, 360), (120, 720)])
def test_sequence_and_seek_sampling_is_explicit_and_repeatable(fps, count):
    from krok_helper.subtitle_render.domain.frame_rate import frame_timestamp
    times = sequence_times(start_ms=0, duration_ms=6000, fps=fps)
    assert len(times) == count
    assert times[0] == 0 and times[-1] < 6000
    assert len(set(times)) == count
    assert seek_order(times) == seek_order(times)
    assert set(seek_order(times)) == set(times)
    assert seek_order(times) != times
    assert times == tuple(frame_timestamp(i, fps) for i in range(count))


def test_real_fixture_selects_nonempty_line_and_its_actual_time_window(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from scripts import subtitle_render_corpus as corpus
    from krok_helper.subtitle_render.domain.models import Style, TimingTrack, TimingLine, TimingChar, style_to_dict
    directory = tmp_path / "songs/Dark spiral journey"
    directory.mkdir(parents=True)
    (directory / "1.n3proj").touch()
    (directory / "Dark spiral journey.lrc").touch()
    monkeypatch.setattr(corpus, "REPO_ROOT", tmp_path / "repo")
    monkeypatch.setattr(corpus, "load_n3proj", lambda path: SimpleNamespace(project_data={"style": style_to_dict(Style())}))
    track = TimingTrack(lines=[TimingLine(chars=[], is_blank=True) for _ in range(5)] + [
        TimingLine(chars=[TimingChar("A", 12000)], end_ms=15000)])
    monkeypatch.setattr(corpus, "load_nicokara_lrc", lambda path: track)
    result = corpus._real_dark_spiral_scenario()
    assert result.track.lines[0].track_line_index == 5
    assert all(12000 < t < 15000 for t in result.timestamps_ms)


def test_comparison_budgets_never_relax_timing_or_same_gpu_determinism(cases):
    from scripts.subtitle_gpu_baseline.policy import COMPARISON_BUDGETS, budget_categories
    assert COMPARISON_BUDGETS["same_backend"]["byte_identical"] is True
    assert COMPARISON_BUDGETS["semantic"]["time_ms_exact"] is True
    assert COMPARISON_BUDGETS["low_alpha"]["never_ignore_missing_positive_frame"] is True
    categories = set(COMPARISON_BUDGETS["image_categories"])
    assert all(set(budget_categories(case)) <= categories for case in cases)


