from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from krok_helper.audio_alignment import (
    build_aligned_audio_command,
    build_aligned_video_command,
    build_alignment_preview_command,
)
from krok_helper.audio_loudness import (
    LOUDNESS_AUTO,
    LOUDNESS_MANUAL,
    LOUDNESS_OFF,
    MANUAL_GAIN_LIMIT_DB,
    NO_GAIN,
    TRACK_AUDIO,
    TRACK_VIDEO,
    GainPlan,
    LoudnessStats,
    adjusted_track,
    describe_plan,
    gain_filters,
    measure_loudness,
    parse_loudness_summary,
    plan_gain,
)
from krok_helper.errors import ProcessingError

SUMMARY = """\
[Parsed_ebur128_0 @ 000001] Summary:

  Integrated loudness:
    I:         -14.2 LUFS
    Threshold: -24.5 LUFS

  Loudness range:
    LRA:         5.3 LU
    Threshold: -34.6 LUFS
    LRA low:   -18.2 LUFS
    LRA high:  -12.9 LUFS

  True peak:
    Peak:       -3.1 dBFS
"""

VIDEO_PAYLOAD = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "avg_frame_rate": "60/1", "pix_fmt": "yuv420p"},
        {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2},
    ]
}
AUDIO_PAYLOAD = {
    "streams": [{"codec_type": "audio", "codec_name": "flac", "sample_rate": "96000", "channels": 2}]
}


# ---- direction -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("video_target", "keep_video_audio", "expected"),
    [
        (True, True, TRACK_VIDEO),
        (True, False, TRACK_AUDIO),
        (False, True, TRACK_AUDIO),
        (False, False, TRACK_AUDIO),
    ],
)
def test_adjusted_track_is_the_one_written_to_the_output(video_target, keep_video_audio, expected):
    assert adjusted_track(video_target=video_target, keep_video_audio=keep_video_audio) == expected


# ---- parsing -------------------------------------------------------------------


def test_parse_summary_reads_integrated_loudness_and_true_peak():
    stats = parse_loudness_summary("noise before\nI: -99 LUFS (frame log)\n" + SUMMARY)

    assert stats == LoudnessStats(integrated_lufs=-14.2, true_peak_db=-3.1)


def test_parse_summary_treats_silence_as_unmeasurable():
    silent = SUMMARY.replace("-14.2 LUFS", "-70.0 LUFS").replace("-3.1 dBFS", "-inf dBFS")

    assert parse_loudness_summary(silent) == LoudnessStats(integrated_lufs=None, true_peak_db=None)


def test_parse_summary_without_result_raises():
    with pytest.raises(ProcessingError):
        parse_loudness_summary("Stream mapping: ...\n")


# ---- gain planning -------------------------------------------------------------


def _stats(lufs, peak):
    return LoudnessStats(integrated_lufs=lufs, true_peak_db=peak)


def test_off_mode_never_adjusts():
    plan = plan_gain(LOUDNESS_OFF, track=TRACK_AUDIO, adjusted=_stats(-20, -10), reference=_stats(-8, -1))

    assert plan.gain_db == 0 and not plan.active


def test_auto_mode_matches_reference_loudness_when_headroom_allows():
    plan = plan_gain(LOUDNESS_AUTO, track=TRACK_AUDIO, adjusted=_stats(-14.2, -6.0), reference=_stats(-9.8, -0.3))

    assert plan.gain_db == pytest.approx(4.4)
    assert not plan.limited and not plan.use_limiter
    assert plan.predicted_peak_db == pytest.approx(-1.6)


def test_auto_mode_caps_positive_gain_at_the_peak_ceiling():
    plan = plan_gain(LOUDNESS_AUTO, track=TRACK_AUDIO, adjusted=_stats(-14.2, -3.1), reference=_stats(-9.8, -0.3))

    assert plan.requested_gain_db == pytest.approx(4.4)
    assert plan.gain_db == pytest.approx(2.1)
    assert plan.limited and not plan.use_limiter
    assert plan.predicted_peak_db == pytest.approx(-1.0)


def test_auto_mode_lowers_loud_tracks_freely():
    plan = plan_gain(LOUDNESS_AUTO, track=TRACK_VIDEO, adjusted=_stats(-8.0, 0.4), reference=_stats(-14.0, -2.0))

    assert plan.gain_db == pytest.approx(-6.0) and not plan.limited


def test_auto_mode_does_not_lower_a_track_just_because_it_already_exceeds_the_ceiling():
    plan = plan_gain(LOUDNESS_AUTO, track=TRACK_AUDIO, adjusted=_stats(-12.0, -0.2), reference=_stats(-10.0, -1.0))

    assert plan.gain_db == 0 and plan.limited


def test_auto_mode_without_measurements_is_unavailable():
    plan = plan_gain(LOUDNESS_AUTO, track=TRACK_AUDIO, adjusted=_stats(-14, -3), reference=_stats(None, None))

    assert plan.unavailable and not plan.active


def test_manual_mode_caps_by_default_and_limits_only_when_allowed():
    capped = plan_gain(LOUDNESS_MANUAL, track=TRACK_AUDIO, adjusted=_stats(-14, -3), reference=None, manual_gain_db=5)
    limited = plan_gain(
        LOUDNESS_MANUAL, track=TRACK_AUDIO, adjusted=_stats(-14, -3), reference=None,
        manual_gain_db=5, allow_limiter=True,
    )

    assert capped.gain_db == pytest.approx(2.0) and capped.limited and not capped.use_limiter
    assert limited.gain_db == pytest.approx(5.0) and limited.use_limiter and not limited.limited
    assert limited.predicted_peak_db == pytest.approx(2.0)


def test_manual_mode_skips_limiter_when_gain_fits_and_clamps_range():
    fits = plan_gain(
        LOUDNESS_MANUAL, track=TRACK_AUDIO, adjusted=_stats(-14, -6), reference=None,
        manual_gain_db=3, allow_limiter=True,
    )
    clamped = plan_gain(LOUDNESS_MANUAL, track=TRACK_AUDIO, adjusted=None, reference=None, manual_gain_db=-99)

    assert fits.gain_db == pytest.approx(3.0) and not fits.use_limiter
    assert clamped.gain_db == pytest.approx(-MANUAL_GAIN_LIMIT_DB)


def test_gain_filters():
    assert gain_filters(NO_GAIN) == []
    assert gain_filters(GainPlan(mode=LOUDNESS_AUTO, gain_db=-2.5)) == ["volume=-2.50dB:precision=double"]
    limiter = gain_filters(GainPlan(mode=LOUDNESS_MANUAL, gain_db=4.0, use_limiter=True))
    assert limiter[0] == "volume=4.00dB:precision=double"
    assert limiter[1].startswith("alimiter=limit=0.8913:")
    assert "level=0" in limiter[1] and "latency=1" in limiter[1]


def test_describe_plan():
    assert describe_plan(NO_GAIN) is None
    message = describe_plan(GainPlan(mode=LOUDNESS_AUTO, gain_db=2.1, requested_gain_db=4.4, limited=True))
    assert message.template.startswith("响度: {track} 增益 {gain}（受峰值上限限制")


# ---- export / preview commands -------------------------------------------------


def _filter_complex(command):
    return command[command.index("-filter_complex") + 1]


def test_audio_export_without_gain_is_unchanged():
    base = build_aligned_audio_command("ffmpeg", Path("a.flac"), Path("o.wav"), 1.0, source_payload=AUDIO_PAYLOAD)
    off = build_aligned_audio_command(
        "ffmpeg", Path("a.flac"), Path("o.wav"), 1.0, source_payload=AUDIO_PAYLOAD,
        gain_plan=GainPlan(mode=LOUDNESS_AUTO, unavailable=True),
    )

    assert base == off
    assert base[base.index("-af") + 1] == "adelay=1000:all=1"


def test_audio_export_appends_gain_after_delay_and_dithers_16_bit():
    payload = {"streams": [{"codec_type": "audio", "codec_name": "pcm_s16le", "sample_fmt": "s16"}]}
    command = build_aligned_audio_command(
        "ffmpeg", Path("a.wav"), Path("o.wav"), 0.5, source_payload=payload,
        gain_plan=GainPlan(mode=LOUDNESS_AUTO, adjusted_track=TRACK_AUDIO, gain_db=3.0),
    )

    assert command[command.index("-af") + 1] == (
        "adelay=500:all=1,volume=3.00dB:precision=double,aresample=osf=s16:dither_method=triangular"
    )


def test_audio_export_ignores_plans_for_the_video_track():
    command = build_aligned_audio_command(
        "ffmpeg", Path("a.flac"), Path("o.wav"), -1.0, source_payload=AUDIO_PAYLOAD,
        gain_plan=GainPlan(mode=LOUDNESS_AUTO, adjusted_track=TRACK_VIDEO, gain_db=3.0),
    )

    assert "-af" not in command


def test_video_export_applies_gain_to_replacement_audio():
    plan = GainPlan(mode=LOUDNESS_AUTO, adjusted_track=TRACK_AUDIO, gain_db=-1.5)
    command = build_aligned_video_command(
        "ffmpeg", Path("v.mp4"), Path("a.flac"), Path("o.mp4"), 0.0,
        source_payload=VIDEO_PAYLOAD, audio_payload=AUDIO_PAYLOAD, gain_plan=plan,
    )

    assert "[1:a:0]asetpts=PTS-STARTPTS,volume=-1.50dB:precision=double[a]" in _filter_complex(command)


def test_video_export_applies_gain_to_kept_video_audio_after_delay():
    plan = GainPlan(mode=LOUDNESS_MANUAL, adjusted_track=TRACK_VIDEO, gain_db=2.0, use_limiter=True)
    command = build_aligned_video_command(
        "ffmpeg", Path("v.mp4"), Path("a.flac"), Path("o.mp4"), 0.25,
        source_payload=VIDEO_PAYLOAD, audio_payload=AUDIO_PAYLOAD,
        use_source_video_audio=True, gain_plan=plan,
    )

    audio_chain = _filter_complex(command).split(";")[-1]
    assert audio_chain.startswith("[0:a:0]asetpts=PTS-STARTPTS,adelay=250:all=1,volume=2.00dB:precision=double,alimiter=")
    assert audio_chain.endswith("[a]")


def test_video_export_without_gain_is_unchanged():
    kwargs = dict(source_payload=VIDEO_PAYLOAD, audio_payload=AUDIO_PAYLOAD)
    base = build_aligned_video_command("ffmpeg", Path("v.mp4"), Path("a.flac"), Path("o.mp4"), 0.0, **kwargs)
    mismatched = build_aligned_video_command(
        "ffmpeg", Path("v.mp4"), Path("a.flac"), Path("o.mp4"), 0.0, **kwargs,
        gain_plan=GainPlan(mode=LOUDNESS_AUTO, adjusted_track=TRACK_VIDEO, gain_db=3.0),
    )

    assert base == mismatched
    assert "[1:a:0]asetpts=PTS-STARTPTS[a]" in _filter_complex(base)


def test_preview_applies_gain_only_to_the_adjusted_track():
    plan = GainPlan(mode=LOUDNESS_AUTO, adjusted_track=TRACK_AUDIO, gain_db=4.0)
    command = build_alignment_preview_command(
        "ffmpeg", Path("v.mp4"), Path("a.flac"), 0.0, target_track="video", gain_plan=plan,
    )
    graph = _filter_complex(command)

    assert "[0:a:0]asetpts=PTS-STARTPTS[video_preview]" in graph
    assert "[1:a:0]asetpts=PTS-STARTPTS,volume=4.00dB:precision=double[audio_preview]" in graph


@pytest.mark.parametrize(("solo", "kept", "dropped"), [(TRACK_VIDEO, "v.mp4", "a.flac"), (TRACK_AUDIO, "a.flac", "v.mp4")])
def test_preview_solo_plays_a_single_track(solo, kept, dropped):
    command = build_alignment_preview_command(
        "ffmpeg", Path("v.mp4"), Path("a.flac"), 0.0, target_track="video", solo_track=solo,
    )

    assert kept in command and dropped not in command
    assert "amix" not in _filter_complex(command)
    assert _filter_complex(command).startswith("[0:a:0]asetpts=PTS-STARTPTS")


# ---- real ffmpeg ---------------------------------------------------------------


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")
def test_measured_gain_brings_track_to_reference_loudness(tmp_path):
    import subprocess

    def tone(path: Path, volume_db: float) -> None:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
             "-i", f"sine=frequency=440:sample_rate=48000:duration=6,volume={volume_db}dB",
             "-ac", "2", "-c:a", "pcm_s24le", str(path)],
            check=True,
        )

    quiet, loud, out = tmp_path / "quiet.wav", tmp_path / "loud.wav", tmp_path / "out.wav"
    tone(quiet, -12.0)
    tone(loud, -4.0)
    logs: list[str] = []
    quiet_stats = measure_loudness(quiet, None, logs.append, label="quiet")
    loud_stats = measure_loudness(loud, None, logs.append, label="loud")
    plan = plan_gain(LOUDNESS_AUTO, track=TRACK_AUDIO, adjusted=quiet_stats, reference=loud_stats)
    assert plan.gain_db == pytest.approx(8.0, abs=0.1) and not plan.limited

    payload = {"streams": [{"codec_type": "audio", "codec_name": "pcm_s24le", "sample_fmt": "s32",
                            "bits_per_raw_sample": "24", "sample_rate": "48000", "channels": 2}]}
    subprocess.run(
        build_aligned_audio_command("ffmpeg", quiet, out, 0.0, source_payload=payload, gain_plan=plan),
        check=True, capture_output=True,
    )
    result = measure_loudness(out, None, logs.append, label="out")
    assert result.integrated_lufs == pytest.approx(loud_stats.integrated_lufs, abs=0.1)


# ---- settings ------------------------------------------------------------------


def test_loudness_settings_round_trip_and_reject_unknown_modes():
    from dataclasses import asdict

    from krok_helper.settings import AppSettings, _settings_from_payload

    restored = _settings_from_payload(asdict(AppSettings(align_loudness_mode="manual", align_loudness_allow_limiter=True)))
    assert restored.align_loudness_mode == "manual" and restored.align_loudness_allow_limiter is True
    assert _settings_from_payload({"align_loudness_mode": "loud"}).align_loudness_mode == LOUDNESS_OFF
    assert _settings_from_payload({}).align_loudness_mode == LOUDNESS_OFF


# ---- card ----------------------------------------------------------------------


def _card(qtbot):
    from krok_helper.alignment.loudness_card import LoudnessCard

    card = LoudnessCard()
    qtbot.addWidget(card)
    return card


def test_compact_card_keeps_measurements_and_audition_visible(qtbot):
    from krok_helper.alignment.loudness_card import MEASURE_READY

    card = _card(qtbot)
    card.setFixedWidth(380)
    card.set_measurement(_stats(-9.0, -0.5), _stats(-14.0, -6.0), state=MEASURE_READY)
    card.show()
    card._solo_buttons[TRACK_AUDIO].click()

    heights = {}
    for mode in (LOUDNESS_MANUAL, LOUDNESS_AUTO, LOUDNESS_OFF):
        card._mode_buttons[mode].click()
        qtbot.waitUntil(lambda: all(section._motion.state() == section._motion.State.Stopped
                                    for section in (card._manual, card._details)))
        card.adjustSize()
        card.layout().activate()
        heights[mode] = card.height()
        assert card.video_value.isVisible() and card.audio_value.isVisible()
        assert card.preview_solo() == TRACK_AUDIO
        assert card.note_label.isVisible() == (mode != LOUDNESS_OFF)
        assert card.manual_widget.isVisible() == (mode == LOUDNESS_MANUAL)
        for top, bottom in zip(card._mode_buttons.values(), card._solo_buttons.values()):
            assert bottom.isVisible() and top.x() == bottom.x()
            assert bottom.geometry().bottom() < card.height()
    assert heights[LOUDNESS_OFF] < heights[LOUDNESS_AUTO] < heights[LOUDNESS_MANUAL]


def test_segment_motion_retargets_without_delaying_selection(qtbot, monkeypatch):
    from PyQt6.QtCore import QAbstractAnimation, QRectF, Qt
    from krok_helper import ui_motion

    monkeypatch.setattr(ui_motion, "can_animate", lambda widget: widget.isVisible())
    card = _card(qtbot)
    card.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    card.setFixedWidth(380)
    card.show()
    group = card._mode_group
    manual = card._mode_buttons[LOUDNESS_MANUAL]
    auto = card._mode_buttons[LOUDNESS_AUTO]
    manual.click()
    assert card.mode() == LOUDNESS_MANUAL
    group._slide.setCurrentTime(30)
    midway = group.highlight_rect()
    assert 0 < midway.x() < manual.x()
    card.grab()
    auto.click()
    assert card.mode() == LOUDNESS_AUTO
    assert group.highlight_rect() == midway
    card.hide()
    assert group._slide.state() == QAbstractAnimation.State.Stopped
    assert group.highlight_rect() == QRectF(auto.geometry())
    card.show()
    monkeypatch.setattr(ui_motion, "can_animate", lambda widget: False)
    manual.click()
    assert group._slide.state() == QAbstractAnimation.State.Stopped
    assert group.highlight_rect() == QRectF(manual.geometry())


def test_card_auto_mode_follows_target_and_measurement(qtbot):
    from krok_helper.alignment.loudness_card import MEASURE_READY

    card = _card(qtbot)
    card.set_mode(LOUDNESS_AUTO)
    assert card.needs_measurement()
    assert card.gain_plan().unavailable

    card.set_measurement(_stats(-9.0, -0.5), _stats(-14.0, -6.0), state=MEASURE_READY)
    plan = card.gain_plan()
    assert plan.adjusted_track == TRACK_AUDIO and plan.gain_db == pytest.approx(5.0)

    with qtbot.waitSignal(card.planChanged):
        card.set_target(video_target=True, keep_video_audio=True)
    plan = card.gain_plan()
    assert plan.adjusted_track == TRACK_VIDEO and plan.gain_db == pytest.approx(-5.0)
    assert not card.needs_measurement()


def test_card_manual_gain_seeds_from_auto_and_resets_with_new_material(qtbot):
    from krok_helper.alignment.loudness_card import MEASURE_READY

    card = _card(qtbot)
    card.set_mode(LOUDNESS_MANUAL)
    assert card.manual_widget.isVisibleTo(card)
    card.set_measurement(_stats(-9.0, -0.5), _stats(-14.0, -9.0), state=MEASURE_READY)
    assert card.manual_gain_db() == pytest.approx(5.0)

    card.manual_slider.setValue(73)
    assert card.manual_spin.value() == pytest.approx(7.3)
    # 7.3 dB 会让 -9 dBTP 冲到 -1.7，仍在上限内；再推高就压到上限，勾选限幅器后才保留。
    card.manual_spin.setValue(12.0)
    assert card.gain_plan().gain_db == pytest.approx(8.0) and card.gain_plan().limited
    card.limiter_check.setChecked(True)
    assert card.gain_plan().gain_db == pytest.approx(12.0) and card.gain_plan().use_limiter

    # 手动改过的值不被新的测量结果覆盖。
    card.set_measurement(_stats(-9.0, -0.5), _stats(-14.0, -9.0), state=MEASURE_READY)
    assert card.manual_gain_db() == pytest.approx(12.0)

    card.reset_for_new_material()
    assert card.manual_gain_db() == 0 and card.needs_measurement()


def test_card_planner_freezes_settings_for_worker_threads(qtbot):
    card = _card(qtbot)
    card.set_mode(LOUDNESS_AUTO)
    planner = card.planner()
    card.set_mode(LOUDNESS_OFF)

    assert planner(_stats(-9.0, -0.5), _stats(-14.0, -6.0)).gain_db == pytest.approx(5.0)
    assert not card.gain_plan().active


def test_card_preview_solo(qtbot):
    card = _card(qtbot)
    assert card.preview_solo() is None
    with qtbot.waitSignal(card.previewSoloChanged):
        card._solo_buttons[TRACK_VIDEO].click()
    assert card.preview_solo() == TRACK_VIDEO
