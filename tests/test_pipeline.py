"""Hi-Res 混流 ffmpeg 命令构建。

重点盯流映射：MOV 输入带 tmcd 时间码 data 流时，Matroska 输出会拒绝写
header，必须显式丢掉 data 流（2026-08 用户反馈 MOV 封装失败）。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from krok_helper.errors import ExportCancelled, ProcessingError
from krok_helper.ffmpeg import find_tool
from krok_helper.models import AudioStreamInfo, MediaInfo
from krok_helper.pipeline import (
    AudioTrack,
    OUTPUT_NAME_MODE_FIXED,
    build_align_audio_command,
    build_audio_normalization_command,
    build_mux_command,
    build_tracks_mux_command,
    ensure_outputs_do_not_overwrite_inputs,
    flac_track_title,
    mux_output,
    resolve_multi_output_path,
    run_pipeline,
    validate_hires_tracks,
)


def _map_args(command: list[str]) -> list[str]:
    args = []
    index = 0
    while index < len(command):
        if command[index] == "-map":
            args.append(command[index + 1])
            index += 2
        else:
            index += 1
    return args


class TestBuildMuxCommand:
    def test_data_streams_are_dropped_from_the_video_input(self, tmp_path: Path) -> None:
        command = build_mux_command(
            ffmpeg_path="ffmpeg",
            video_path=tmp_path / "v.mov",
            audio_path=tmp_path / "a.flac",
            output_path=tmp_path / "o.mkv",
            audio_title="Hi-Res Audio",
        )
        assert _map_args(command) == ["0", "-0:a", "-0:d", "1:a:0"]

    def test_tracks_have_independent_titles_and_exactly_one_default(self, tmp_path):
        command = build_tracks_mux_command(
            "ffmpeg", tmp_path / "video.mov", [
                AudioTrack(tmp_path / "a.flac", "原唱"),
                AudioTrack(tmp_path / "b.flac", "伴奏 +2", True),
                AudioTrack(tmp_path / "c.flac", "和声"),
            ], tmp_path / "o.mkv",
        )
        assert _map_args(command) == ["0", "-0:a", "-0:d", "1:a:0", "2:a:0", "3:a:0"]
        assert [command[command.index(f"-disposition:a:{i}") + 1] for i in range(3)] == ["0", "default", "0"]
        assert command[command.index("-metadata:s:a:1") + 1] == "title=伴奏 +2"
        assert command[command.index("-c") + 1] == "copy"

    def test_mp4_encodes_only_the_new_audio_tracks(self, tmp_path):
        command = build_tracks_mux_command(
            "ffmpeg", tmp_path / "video.mov", [
                AudioTrack(tmp_path / "a.flac", "原唱"),
                AudioTrack(tmp_path / "b.flac", "伴奏 +2", True),
            ], tmp_path / "o.mp4",
        )
        assert _map_args(command) == ["0:V:0", "1:a:0", "2:a:0"]
        for flag, value in {
            "-c:v": "copy", "-c:a": "aac", "-profile:a": "aac_low", "-b:a": "320k",
            "-ar:a": "48000", "-ac:a": "2", "-movflags": "+faststart",
            "-disposition:a:0": "0", "-disposition:a:1": "default",
        }.items():
            assert command[command.index(flag) + 1] == value
        assert [command[i + 1] for i, arg in enumerate(command) if arg == "-metadata:s:a:1"] == [
            "title=伴奏 +2", "handler_name=伴奏 +2",
        ]


def test_flac_title_omits_unknown_depth(tmp_path):
    info = MediaInfo(tmp_path / "song.flac", 1, 0, 1, 0, sample_rate=48000)
    assert flac_track_title("原唱", info) == "原唱 (FLAC 48000Hz)"
    info.audio_bits_per_sample = 32
    assert flac_track_title("Hi-Res Audio", info) == "Hi-Res Audio (FLAC 32bit/48000Hz)"


def test_multi_template_is_independent_of_single_track_templates(tmp_path):
    video = tmp_path / "成片.mp4"
    assert resolve_multi_output_path(video, tmp_path, "{video_name}_合并.mkv") == tmp_path / "成片_合并.mkv"
    for suffix in ("", ".mkv", ".MP4"):
        template = "{video_name}_合并" + suffix
        assert resolve_multi_output_path(video, tmp_path, template, "mp4") == tmp_path / "成片_合并.mp4"
        assert resolve_multi_output_path(video, tmp_path, template) == tmp_path / "成片_合并.mkv"
    with pytest.raises(ProcessingError, match="分别导出"):
        run_pipeline(video, tmp_path / "a.flac", multi_format="mp4")
    with pytest.raises(ProcessingError, match="MKV 或 MP4"):
        resolve_multi_output_path(video, tmp_path, "out", "mov")
    with pytest.raises(ProcessingError, match="audio_name"):
        resolve_multi_output_path(video, tmp_path, "{audio_name}")


@pytest.mark.parametrize("suffix", [".mkv", ".mp4"])
@pytest.mark.parametrize("cancel", [False, True])
def test_interrupted_mux_does_not_replace_an_existing_file(monkeypatch, tmp_path, cancel, suffix):
    from krok_helper import pipeline
    output = tmp_path / f"old{suffix}"
    output.write_bytes(b"finished")
    video = MediaInfo(tmp_path / "video.mp4", 1, 1, 0, 0)

    def interrupt(command, logger, **kwargs):
        assert Path(command[-1]).suffix == suffix
        Path(command[-1]).write_bytes(b"incomplete")
        raise (ExportCancelled if cancel else ProcessingError)("stop")

    monkeypatch.setattr(pipeline, "run_command", interrupt)
    with pytest.raises(ExportCancelled if cancel else ProcessingError, match="stop"):
        mux_output("ffmpeg", print, video, [
            AudioTrack(tmp_path / "one.flac", "One", True),
            AudioTrack(tmp_path / "two.flac", "Two"),
        ], output, "multi")
    assert list(tmp_path.iterdir()) == [output]
    assert output.read_bytes() == b"finished"


def test_mp4_incompatible_video_reports_codec_without_transcoding(tmp_path, monkeypatch):
    from krok_helper import pipeline

    def unsupported(command, logger, **kwargs):
        assert command[command.index("-c:v") + 1] == "copy"
        logger("[mp4] Could not find tag for codec ffv1 in stream #0, codec not currently supported in container")
        raise ProcessingError("exit 1")

    monkeypatch.setattr(pipeline, "run_command", unsupported)
    with pytest.raises(ProcessingError, match="ffv1.*MP4.*MKV"):
        mux_output("ffmpeg", print, MediaInfo(tmp_path / "a.mkv", 1, 1, 0, 0), [
            AudioTrack(tmp_path / "a.flac", "A", True), AudioTrack(tmp_path / "b.flac", "B"),
        ], tmp_path / "out.mp4", "multi")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("bad_track", [
    AudioStreamInfo("flac", 44100, 24, 2),
    AudioStreamInfo("flac", 96000, 16, 2),
    AudioStreamInfo("flac", 48000, None, 2),
    AudioStreamInfo("flac", None, 24, 2),
    AudioStreamInfo("flac", 48000, 24, 1),
    AudioStreamInfo("aac", 48000, 24, 2),
])
def test_hires_checks_every_track_before_replacing_the_file(monkeypatch, tmp_path, bad_track):
    from krok_helper import pipeline

    output = tmp_path / "out.mkv"
    output.write_bytes(b"keep")
    video = MediaInfo(tmp_path / "video.mp4", 1, 1, 0, 0)

    def probe(tool, path):
        assert tool == "custom-ffprobe"
        assert path != output and path.read_bytes() == b"new"
        return MediaInfo(path, 1, 1, 2, 0, audio_tracks=(AudioStreamInfo("flac", 48000, 24, 2), bad_track))

    monkeypatch.setattr(pipeline, "probe_media", probe)
    monkeypatch.setattr(pipeline, "run_command", lambda command, *a, **kw: Path(command[-1]).write_bytes(b"new"))
    with pytest.raises(ProcessingError, match="第 2 条音轨未通过 Hi-Res 校验"):
        mux_output("ffmpeg", print, video, [
            AudioTrack(tmp_path / "a.flac", "A", True), AudioTrack(tmp_path / "b.flac", "B"),
        ], output, "multi", ffprobe_path="custom-ffprobe")
    assert list(tmp_path.iterdir()) == [output]
    assert output.read_bytes() == b"keep"


def test_hires_rejects_missing_tracks(tmp_path):
    info = MediaInfo(tmp_path / "out.mkv", 1, 1, 1, 0, audio_tracks=(AudioStreamInfo("flac", 96000, 32, 2),))
    validate_hires_tracks(info, 1)
    with pytest.raises(ProcessingError, match="音轨数量不符"):
        validate_hires_tracks(info, 2)


class TestBuildAlignAudioCommand:
    @pytest.mark.parametrize("fit_video, expected", [(False, 12), (True, 10)])
    def test_longer_audio_is_trimmed_only_for_multi_track_without_rolls(self, tmp_path, fit_video, expected):
        command = build_align_audio_command(
            "ffmpeg", tmp_path / "v.mp4", tmp_path / "a.flac", tmp_path / "out.flac",
            pre_roll_ms=0, post_roll_ms=0, video_duration_ms=10_000, audio_duration_ms=12_000,
            video_has_audio=True, fit_video=fit_video,
        )
        graph = command[command.index("-filter_complex") + 1]
        assert f"atrim=start=0:end={expected:.6f}" in graph

    def test_audio_shorter_than_video_is_padded_to_video_length(
        self, tmp_path: Path
    ) -> None:
        command = build_align_audio_command(
            "ffmpeg",
            tmp_path / "v.mp4",
            tmp_path / "a.flac",
            tmp_path / "out.flac",
            pre_roll_ms=0,
            post_roll_ms=0,
            video_duration_ms=10_000,
            audio_duration_ms=6_000,
            video_has_audio=True,
        )
        graph = command[command.index("-filter_complex") + 1]
        assert "apad=whole_dur=10.000000" in graph
        assert "atrim=start=0:end=10.000000" in graph
        assert "[0:a:0]" not in graph

    def test_roll_audio_is_preserved_and_main_song_starts_after_pre_roll(
        self, tmp_path: Path
    ) -> None:
        command = build_align_audio_command(
            "ffmpeg",
            tmp_path / "v.mp4",
            tmp_path / "a.flac",
            tmp_path / "out.flac",
            pre_roll_ms=2_000,
            post_roll_ms=3_000,
            video_duration_ms=10_000,
            audio_duration_ms=8_000,
            video_has_audio=True,
        )
        graph = command[command.index("-filter_complex") + 1]
        assert "[0:a:0]atrim=duration=2.000000" in graph
        assert (
            "[0:a:0]apad=whole_dur=10.000000,"
            "atrim=start=7.000000:end=10.000000" in graph
        )
        assert "[1:a:0]atrim=duration=5.000000" in graph
        assert "adelay" not in graph
        assert "concat=n=3:v=0:a=1" in graph
        assert "apad=whole_dur=10.000000" in graph

    def test_roll_audio_prefers_original_files_over_final_video_audio(
        self, tmp_path: Path
    ) -> None:
        pre_audio = tmp_path / "pre.flac"
        post_audio = tmp_path / "post.flac"
        pre_audio.write_bytes(b"pre")
        post_audio.write_bytes(b"post")
        command = build_align_audio_command(
            "ffmpeg",
            tmp_path / "v.mp4",
            tmp_path / "a.flac",
            tmp_path / "out.flac",
            pre_roll_ms=2_000,
            post_roll_ms=3_000,
            video_duration_ms=10_000,
            audio_duration_ms=8_000,
            video_has_audio=True,
            pre_audio_path=pre_audio,
            post_audio_path=post_audio,
        )
        graph = command[command.index("-filter_complex") + 1]
        assert "[2:a:0]atrim=duration=2.000000" in graph
        assert "[3:a:0]atrim=duration=3.000000" in graph
        assert "[0:a:0]" not in graph
        # 原始音频短于段长时，每段先 pad 再 concat，不能把后段整体前移。
        assert graph.count("apad=whole_dur=2.000000") == 1
        assert graph.count("apad=whole_dur=3.000000") == 1
        inputs = [
            command[index + 1]
            for index, token in enumerate(command)
            if token == "-i"
        ]
        assert inputs == [
            str(tmp_path / "v.mp4"),
            str(tmp_path / "a.flac"),
            str(pre_audio),
            str(post_audio),
        ]

    def test_no_video_audio_still_aligns_stem_without_roll_slices(
        self, tmp_path: Path
    ) -> None:
        command = build_align_audio_command(
            "ffmpeg",
            tmp_path / "v.mp4",
            tmp_path / "a.flac",
            tmp_path / "out.flac",
            pre_roll_ms=1_000,
            post_roll_ms=1_000,
            video_duration_ms=5_000,
            audio_duration_ms=3_000,
            video_has_audio=False,
        )
        graph = command[command.index("-filter_complex") + 1]
        assert "[0:a:0]" not in graph
        assert "anullsrc=" in graph
        assert "[1:a:0]atrim=duration=3.000000" in graph
        assert "apad=whole_dur=5.000000" in graph


class TestBuildAudioNormalizationCommand:
    def test_it_always_excludes_non_audio_streams(self, tmp_path: Path) -> None:
        command = build_audio_normalization_command(
            ffmpeg_path="ffmpeg",
            audio_path=tmp_path / "a.mov",
            output_path=tmp_path / "a.flac",
            sample_rate=192000,
        )
        assert _map_args(command) == ["0:a:0"]


@pytest.mark.skipif(
    find_tool("ffmpeg") is None or find_tool("ffprobe") is None,
    reason="本机无 ffmpeg/ffprobe",
)
def test_original_roll_audio_exports_both_outputs_with_high_sample_rate(
    tmp_path: Path,
) -> None:
    ffmpeg = Path(find_tool("ffmpeg"))
    ffprobe = Path(find_tool("ffprobe"))
    video = tmp_path / "final.mp4"
    on = tmp_path / "on.flac"
    off = tmp_path / "off.flac"
    pre = tmp_path / "pre.flac"
    post = tmp_path / "post.flac"
    subprocess.run(
        [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", str(video),
        ],
        check=True,
    )
    for path, frequency in ((on, 880), (off, 220)):
        subprocess.run(
            [
                str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration=0.8",
                "-c:a", "flac", str(path),
            ],
            check=True,
        )
    for path, frequency in ((pre, 660), (post, 770)):
        subprocess.run(
            [
                str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi",
                "-i", f"sine=frequency={frequency}:duration=0.5:sample_rate=96000",
                "-c:a", "flac", "-sample_fmt", "s32", str(path),
            ],
            check=True,
        )
    outputs = run_pipeline(
        video_path=video,
        on_vocal_path=on,
        off_vocal_paths=[off],
        output_dir=tmp_path / "out",
        ffmpeg_dir=ffmpeg.parent,
        pre_roll_ms=500,
        post_roll_ms=500,
        pre_audio_path=pre,
        post_audio_path=post,
    )
    assert len(outputs) == 2
    for output in outputs:
        assert output.is_file()
        probe = json.loads(
            subprocess.check_output(
                [str(ffprobe), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(output)]
            )
        )
        audio = next(s for s in probe["streams"] if s["codec_type"] == "audio")
        assert int(audio["sample_rate"]) == 96000
        assert audio["tags"]["title"] == f"Hi-Res Audio (FLAC {audio['bits_per_raw_sample']}bit/96000Hz)"
        assert abs(float(probe["format"]["duration"]) - 2.0) < 0.05

    combined, = run_pipeline(
        video, on, off, multi_tracks=(AudioTrack(off, "伴奏"), AudioTrack(on, "原唱", True)),
        pre_roll_ms=500, post_roll_ms=500, pre_audio_path=pre, post_audio_path=post,
    )
    assert combined.name == "final_multi.mkv"
    first, second = (_pcm(combined, i) for i in (0, 1))
    for i, data in enumerate((first, second)):
        assert len(data) == 2 * 96000 * 8
        assert data == _pcm(outputs[1 - i], 0)
    half_second = 48000 * 8
    assert first[:half_second] == second[:half_second]
    assert first[-half_second:] == second[-half_second:]
    assert first[half_second:-half_second] != second[half_second:-half_second]

    playback, = run_pipeline(
        video, on, off, multi_tracks=(AudioTrack(off, "伴奏"), AudioTrack(on, "原唱", True)),
        multi_format="mp4", pre_roll_ms=500, post_roll_ms=500, pre_audio_path=pre, post_audio_path=post,
    )
    assert playback.name == "final_multi.mp4" and combined.is_file()
    # AAC 有损，分别检测片头、主段和片尾 200 ms 内的主频，不要求 PCM 逐字节相同。
    for i, main_hz in enumerate((220, 880)):
        samples = np.frombuffer(_pcm(playback, i), dtype="<i4")[::2]
        for start_ms, hz in ((100, 660), (700, main_hz), (1700, 770)):
            segment = samples[start_ms * 48:(start_ms + 200) * 48]
            assert np.argmax(np.abs(np.fft.rfft(segment))) * 5 == hz


def _pcm(path: Path, index: int) -> bytes:
    return subprocess.check_output([
        find_tool("ffmpeg"), "-v", "error", "-i", str(path), "-map", f"0:a:{index}",
        "-f", "s32le", "-",
    ])


def test_multi_track_replace_keeps_subtitles_and_attachment_tags(tmp_path):
    ffmpeg = find_tool("ffmpeg")
    video = tmp_path / "字幕附件.mkv"
    files = [tmp_path / name for name in ("伴奏.flac", "伴奏+2.flac")]
    for index, path in enumerate(files):
        subprocess.run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={330 + index * 200}:duration=1",
            "-c:a", "flac", str(path),
        ], check=True)
    # 未知附件类型需要 filename 和 mimetype 两个标签才能无损复制。
    subprocess.run([
        ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=size=160x90:duration=1",
        "-i", str(files[0]), "-f", "srt", "-i", "pipe:0",
        "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2:s",
        "-c:v", "libx264", "-c:a", "copy", "-c:s", "srt", "-metadata:s:s:0", "language=jpn",
        "-attach", str(files[0]), "-metadata:s:t:0", "mimetype=application/octet-stream",
        "-metadata:s:t:0", "filename=test.bin", str(video),
    ], input=b"1\n00:00:00,100 --> 00:00:00,900\ntest\n\n", check=True)
    result, = run_pipeline(
        video, None, off_vocal_paths=files,
        multi_tracks=[AudioTrack(files[0], "伴奏", True), AudioTrack(files[1], "伴奏+2")],
    )
    streams = json.loads(subprocess.check_output([
        find_tool("ffprobe"), "-v", "error", "-show_streams", "-of", "json", str(result),
    ]))["streams"]
    assert [s["codec_type"] for s in streams].count("audio") == 2
    assert next(s for s in streams if s["codec_type"] == "subtitle")["tags"]["language"] == "jpn"
    attachment = next(s for s in streams if s["codec_type"] == "attachment")
    assert attachment["tags"]["filename"] == "test.bin"
    assert attachment["tags"]["mimetype"] == "application/octet-stream"

    logs = []
    mp4, = run_pipeline(
        video, None, off_vocal_paths=files, multi_format="mp4", logger=logs.append,
        multi_tracks=[AudioTrack(files[0], "伴奏", True), AudioTrack(files[1], "伴奏+2")],
    )
    assert any("独立字幕和附件" in line for line in logs)
    streams = json.loads(subprocess.check_output([
        find_tool("ffprobe"), "-v", "error", "-show_streams", "-of", "json", str(mp4),
    ]))["streams"]
    assert [s["codec_name"] for s in streams] == ["h264", "aac", "aac"]


@pytest.mark.parametrize("multi_format", ["mkv", "mp4"])
def test_multi_track_mux_uses_picture_duration_and_preserves_specs_and_order(tmp_path, multi_format):
    video = tmp_path / "有原声.mov"
    vocal, backing, harmony = (tmp_path / name for name in ("原唱.wav", "伴奏.wav", "和声.wav"))
    ffmpeg = find_tool("ffmpeg")
    subprocess.run([
        ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=110:duration=3", "-timecode", "00:00:00:00",
        "-c:v", "libx264", "-c:a", "aac", str(video),
    ], check=True)
    for path, rate, seconds, freq in (
        (vocal, 44100, 3, 440), (backing, 96000, 1, 550), (harmony, 48000, 2, 660),
    ):
        subprocess.run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i",
            f"sine=frequency={freq}:sample_rate={rate}:duration={seconds}", str(path),
        ], check=True)
    logs = []
    tracks = (AudioTrack(harmony, "和声 +2"), AudioTrack(backing, "伴奏", True), AudioTrack(vocal, "原唱"))
    result, = run_pipeline(
        video, vocal, off_vocal_paths=[backing, harmony], multi_tracks=tracks, logger=logs.append,
        output_name_mode=OUTPUT_NAME_MODE_FIXED, multi_name_template="{video_name}_三轨",
        multi_format=multi_format,
    )
    assert result.name == f"有原声_三轨.{multi_format}"
    assert any("裁去末尾 1.000 秒" in line for line in logs)
    probe = json.loads(subprocess.check_output([
        find_tool("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-of", "json", str(result),
    ]))
    assert float(probe["format"]["duration"]) == pytest.approx(2, abs=0.01)
    mp4 = multi_format == "mp4"
    assert [s["codec_name"] for s in probe["streams"]] == ["h264"] + ["aac" if mp4 else "flac"] * 3
    assert any("Hi-Res 校验通过" in line for line in logs) == (not mp4)
    rates = (48000, 48000, 48000) if mp4 else (48000, 96000, 48000)
    for i, (track, rate, stream) in enumerate(zip(tracks, rates, probe["streams"][1:])):
        assert int(stream["sample_rate"]) == rate
        assert stream["channels"] == 2
        assert stream["disposition"]["default"] == int(track.is_default)
        if mp4:
            assert stream["tags"]["handler_name"] == track.title
            assert stream["profile"] == "LC"
            assert float(stream["start_time"]) == pytest.approx(0, abs=0.001)
            assert float(stream["duration"]) == pytest.approx(2, abs=0.01)
        else:
            assert int(stream["bits_per_raw_sample"]) >= 24
            assert stream["tags"]["title"] == f"{track.title} (FLAC {stream['bits_per_raw_sample']}bit/{rate}Hz)"
        data = _pcm(result, i)
        # AAC 的最后一帧可能补齐到 1024 个采样。
        assert len(data) == pytest.approx(2 * rate * 8, abs=1024 * 8 if mp4 else 0)
        assert any(data[:rate * 8])
        assert any(data[-rate * 4:]) == (track.path != backing)

    def video_hash(path):
        return subprocess.check_output([
            ffmpeg, "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "streamhash", "-",
        ])

    assert video_hash(video) == video_hash(result)
    with pytest.raises(ProcessingError, match="同一个文件"):
        run_pipeline(result, vocal, off_vocal_paths=[backing, harmony], multi_tracks=tracks,
                     multi_format=multi_format, multi_name_template="{video_name}")


@pytest.mark.skipif(
    find_tool("ffmpeg") is None or find_tool("ffprobe") is None,
    reason="本机无 ffmpeg/ffprobe",
)
def test_hires_output_is_always_at_least_48k_for_low_rate_sources(
    tmp_path: Path,
) -> None:
    ffmpeg = Path(find_tool("ffmpeg"))
    ffprobe = Path(find_tool("ffprobe"))
    video = tmp_path / "low.mp4"
    stem = tmp_path / "low.flac"
    subprocess.run(
        [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1:sample_rate=44100",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", str(video),
        ],
        check=True,
    )
    subprocess.run(
        [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=880:duration=1:sample_rate=44100",
            "-c:a", "flac", str(stem),
        ],
        check=True,
    )
    outputs = run_pipeline(
        video_path=video,
        on_vocal_path=stem,
        output_dir=tmp_path / "out",
        ffmpeg_dir=ffmpeg.parent,
    )
    probe = json.loads(
        subprocess.check_output(
            [str(ffprobe), "-v", "error", "-show_streams", "-of", "json", str(outputs[0])]
        )
    )
    audio = next(s for s in probe["streams"] if s["codec_type"] == "audio")
    assert int(audio["sample_rate"]) == 48000


class TestOutputMustNotOverwriteInput:
    """固定名模式下把上次的 off_vocal.mkv 当字幕视频放进来，输出会撞上输入；
    ffmpeg 只会以 EINVAL（Windows 显示 4294967274）退出，必须提前给出原因。"""

    def test_an_output_equal_to_an_input_is_refused(self, tmp_path: Path) -> None:
        video = tmp_path / "off_vocal.mkv"
        video.write_bytes(b"x")
        with pytest.raises(ProcessingError, match="同一个文件"):
            ensure_outputs_do_not_overwrite_inputs(
                [(tmp_path / "on_vocal.mkv", "原唱"), (tmp_path / "off_vocal.mkv", "伴奏")],
                [video, tmp_path / "on.flac", None],
            )

    def test_case_and_relative_spelling_do_not_hide_the_clash(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "Off_Vocal.MKV").write_bytes(b"x")
        if not (tmp_path / "off_vocal.mkv").exists():
            pytest.skip("文件系统区分大小写")
        with pytest.raises(ProcessingError):
            ensure_outputs_do_not_overwrite_inputs(
                [(tmp_path / "off_vocal.mkv", "伴奏")], [Path("Off_Vocal.MKV")]
            )

    def test_distinct_paths_pass(self, tmp_path: Path) -> None:
        ensure_outputs_do_not_overwrite_inputs(
            [(tmp_path / "out" / "off_vocal.mkv", "伴奏")],
            [tmp_path / "off_vocal.mkv", None],
        )


@pytest.mark.skipif(
    find_tool("ffmpeg") is None or find_tool("ffprobe") is None,
    reason="本机无 ffmpeg/ffprobe",
)
def test_fixed_names_refuse_to_overwrite_the_subtitle_video(tmp_path: Path) -> None:
    ffmpeg = Path(find_tool("ffmpeg"))
    video = tmp_path / "off_vocal.mkv"
    off = tmp_path / "inst.flac"
    subprocess.run(
        [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30:duration=1",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
        ],
        check=True,
    )
    subprocess.run(
        [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=220:duration=1",
            "-c:a", "flac", str(off),
        ],
        check=True,
    )
    original = video.read_bytes()
    with pytest.raises(ProcessingError, match="同一个文件"):
        run_pipeline(
            video_path=video,
            on_vocal_path=None,
            off_vocal_paths=[off],
            ffmpeg_dir=ffmpeg.parent,
            output_name_mode=OUTPUT_NAME_MODE_FIXED,
        )
    assert video.read_bytes() == original
