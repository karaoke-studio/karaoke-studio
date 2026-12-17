"""Hi-Res 混流 ffmpeg 命令构建。

重点盯流映射：MOV 输入带 tmcd 时间码 data 流时，Matroska 输出会拒绝写
header，必须显式丢掉 data 流（2026-08 用户反馈 MOV 封装失败）。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from krok_helper.errors import ProcessingError
from krok_helper.ffmpeg import find_tool
from krok_helper.pipeline import (
    OUTPUT_NAME_MODE_FIXED,
    build_align_audio_command,
    build_audio_normalization_command,
    build_mux_command,
    ensure_outputs_do_not_overwrite_inputs,
    run_pipeline,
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


class TestBuildAlignAudioCommand:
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
        assert abs(float(probe["format"]["duration"]) - 2.0) < 0.05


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
