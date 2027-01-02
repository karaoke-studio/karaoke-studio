"""Tests for A8 rawvideo renderer."""

from __future__ import annotations

from collections import deque
from dataclasses import replace
from fractions import Fraction
import math
import os
from pathlib import Path
import shutil
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from krok_helper.errors import ExportCancelled, ProcessingError  # noqa: E402
from krok_helper.ffmpeg import SQUARE_PIXEL_SCALE  # noqa: E402
from krok_helper.subtitle_render.domain.background import IMAGE_EFFECT_PRESETS, ImagePlacement  # noqa: E402
from krok_helper.subtitle_render.engine import renderer  # noqa: E402
import numpy as np  # noqa: E402
from PyQt6.QtGui import QImage  # noqa: E402

from krok_helper.subtitle_render.engine.export.export_command import (
    background_input_args,
    background_scale_chain,
    build_render_command as build_render_command_contract,
    untagged_video_color_params,
    wide_gamut_conversion_filter,
)
from krok_helper.subtitle_render.engine.export.render_job_policy import (  # noqa: E402
    validate_render_job,
)
from krok_helper.subtitle_render.engine.export import (  # noqa: E402
    progress_watchdog as progress_watchdog_module,
)
from krok_helper.subtitle_render.engine.renderer import RenderJob, _frame_count, build_render_command, render_subtitle_video
from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    BackgroundSource,
    Style,
    SubtitleStyleScheme,
    TimingChar,
    TimingLine,
    TimingTrack,
    TitleOverlay,
)


_REAL_WRITE_FRAMES_SKIA = renderer._write_frames_skia


def _fake_skia_writer(process, active_job, total_frames, *_args, **_kwargs):
    process.stdin.write(b"p" * (active_job.width * active_job.height * 4 * total_frames))


@pytest.fixture(autouse=True)
def _fake_skia_export(monkeypatch):
    """Keep export tests off the real Skia sidecar; tests override the writer as needed."""
    monkeypatch.setattr(renderer, "resolve_skia_renderer_path", lambda: Path("skia-sidecar"))
    monkeypatch.setattr(renderer, "_write_frames_skia", _fake_skia_writer)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("a", 0), TimingChar("b", 500)],
                end_ms=1000,
            )
        ]
    )


def _static_style(**changes) -> Style:
    """条带 / 几何用例的基准样式：动画默认值不该左右这些断言。

    出厂默认带入场淡入与 utopia 唱字动画，安全边必须覆盖动画行程，条带因此从
    142px 涨到 358px（1080p）—— 校条带几何的用例先把动画钉死，测动画行程的用例
    自己显式打开。
    """

    return Style(
        entry_anim="none",
        exit_anim="none",
        karaoke_anim="inherit",
        sync_entry=False,
        sync_ending=False,
        sync_each_page=False,
        **changes,
    )


def _job(tmp_path: Path, *, include_audio: bool = True) -> RenderJob:
    background = tmp_path / "bg.mp4"
    background.write_bytes(b"not-real-video")
    return RenderJob(
        track=_track(),
        style=_static_style(font_size_px=24),
        background_video_path=background,
        output_path=tmp_path / "out.mp4",
        width=320,
        height=180,
        fps=60,
        duration_ms=1000,
        include_audio=include_audio,
        gpu_export_enabled=False,
    )


@pytest.mark.parametrize("fps,rate", [(30000 / 1001, "30000/1001"), (60000 / 1001, "60000/1001"), (48, "48"), (1200, "1200")])
def test_export_command_preserves_fractional_frame_rate(tmp_path, fps, rate):
    job = replace(_job(tmp_path), fps=fps)
    command = build_render_command("ffmpeg", job)
    assert command[command.index("-r") + 1] == rate
    graph = command[command.index("-filter_complex") + 1]
    assert f"fps={rate}," in graph


def test_validate_render_job_rejects_output_path_that_is_a_directory(tmp_path):
    job = replace(_job(tmp_path), output_path=tmp_path)

    with pytest.raises(ProcessingError, match="同名文件夹"):
        validate_render_job(job)


def test_build_render_command_contains_rawvideo_overlay_and_audio(tmp_path):
    job = _job(tmp_path, include_audio=True)
    padded = build_render_command("ffmpeg", job)
    assert padded[padded.index("-af") + 1] == "apad"

    command = build_render_command("ffmpeg", job)

    assert command[:2] == ["ffmpeg", "-y"]
    assert "-f" in command
    assert "rawvideo" in command
    # MP4 blends in 4:2:0 by default, so the sidecar sends planar YUVA.
    assert command[command.index("-pix_fmt") + 1] == "yuva420p"
    filter_graph = command[command.index("-filter_complex") + 1]
    assert ("[0:v:0]setparams=range=tv:colorspace=bt709:color_primaries=bt709:"
            "color_trc=bt709,setpts=PTS-STARTPTS[ov]") in filter_graph
    assert "overlay=0:0" in filter_graph
    assert "scale=320:180" in filter_graph
    assert command[command.index("-map") + 1] == "[v]"
    assert "1:a:0?" in command
    assert str(job.output_path) == command[-1]
    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-preset") + 1] == "faster"
    assert command[command.index("-x264-params") + 1] == "subme=2"
    assert command[command.index("-crf") + 1] == "16.5"
    assert command.count("-r") == 2
    assert command[command.index("-fps_mode") + 1] == "cfr"


def test_build_render_command_requests_ffmpeg_progress_heartbeat(tmp_path):
    """导出看门狗靠 ffmpeg 自己的 -progress 计数判断“在慢跑”还是“真停了”。"""

    command = build_render_command("ffmpeg", _job(tmp_path))

    assert command[command.index("-progress") + 1] == "pipe:2"
    assert "-nostats" in command


def test_build_render_command_can_skip_audio(tmp_path):
    command = build_render_command("ffmpeg", _job(tmp_path, include_audio=False))
    assert "1:a:0?" not in command
    assert "-c:a" not in command


def test_build_render_command_uses_independent_audio(tmp_path):
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"fake")
    job = replace(
        _job(tmp_path),
        background_video_path=None,
        background_source=BackgroundSource(kind="solid", color="#000000"),
        audio_path=audio,
    )

    command = build_render_command("ffmpeg", job)

    assert command[command.index(str(audio)) - 1] == "-i"
    assert "2:a:0?" in command
    assert "1:a:0?" not in command


def test_render_job_uses_independent_audio_with_video_background(tmp_path):
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"fake")
    job = replace(_job(tmp_path), audio_path=audio)

    validate_render_job(job)
    command = build_render_command("ffmpeg", job)

    assert command[command.index(str(audio)) - 1] == "-i"
    assert "2:a:0?" in command
    assert "1:a:0?" not in command


def test_build_render_command_rejects_odd_dimensions(tmp_path):
    """H.264/H.265 的 yuv420p 不支持奇数尺寸，必须在渲染前拦下。"""
    with pytest.raises(ProcessingError, match="偶数"):
        build_render_command("ffmpeg", replace(_job(tmp_path), width=321))
    with pytest.raises(ProcessingError, match="偶数"):
        build_render_command("ffmpeg", replace(_job(tmp_path), height=181))


def _image_job(tmp_path: Path, image_fit: str) -> RenderJob:
    image = tmp_path / "bg.png"
    image.write_bytes(b"fake")
    return replace(
        _job(tmp_path, include_audio=False),
        background_video_path=None,
        background_source=BackgroundSource(
            kind="image", path=str(image), image_fit=image_fit
        ),
    )


def _filter_graph(command: list[str]) -> str:
    return command[command.index("-filter_complex") + 1]


def test_background_filter_video_is_always_contain(tmp_path):
    """视频背景固定等比缩放 + 黑边，与预览 KeepAspectRatio + 纯黑底一致。"""
    graph = _filter_graph(build_render_command("ffmpeg", _job(tmp_path, include_audio=False)))
    assert "force_original_aspect_ratio=decrease" in graph
    assert "pad=320:180" in graph
    assert "tpad=stop_mode=add:stop=-1:color=black,trim=" in graph
    assert "bwdif" not in graph


def test_background_filter_interlaced_video_inserts_bwdif_before_scale(tmp_path):
    """仅隔行背景视频在 scale 前自动插入 bwdif，并按目标帧率选择单倍帧/倍帧。"""
    same_fps_job = replace(
        _job(tmp_path, include_audio=False),
        fps=29.97,
        main_background_interlaced=True,
        main_background_source_fps=30000 / 1001,
    )
    same_graph = _filter_graph(build_render_command("ffmpeg", same_fps_job))
    assert f"[1:v:0]bwdif=mode=0:parity=-1:deint=1,{SQUARE_PIXEL_SCALE},scale=320:180" in same_graph

    double_fps_job = replace(same_fps_job, fps=60)
    double_graph = _filter_graph(build_render_command("ffmpeg", double_fps_job))
    assert f"[1:v:0]bwdif=mode=1:parity=-1:deint=1,{SQUARE_PIXEL_SCALE},scale=320:180" in double_graph


def test_roll_background_graph_deinterlaces_interlaced_main_and_roll_video(tmp_path):
    """前黑/后黑视频段与主段：逐行不动，隔行在 fill/scale 前自动插入 bwdif。"""
    from krok_helper.subtitle_render.domain.roll import RollSegmentConfig

    intro = tmp_path / "intro.mp4"
    intro.write_bytes(b"fake")
    base_job = _job(tmp_path, include_audio=False)

    progressive_job = replace(
        base_job,
        fps=30,
        pre_roll=RollSegmentConfig(
            enabled=True,
            duration_ms=1000,
            source=BackgroundSource(kind="video", path=str(intro)),
            source_interlaced=False,
        ),
    )
    progressive_graph = _filter_graph(build_render_command("ffmpeg", progressive_job))
    assert "bwdif" not in progressive_graph

    interlaced_job = replace(
        progressive_job,
        fps=60,
        main_background_interlaced=True,
        main_background_source_fps=30000 / 1001,
        pre_roll=RollSegmentConfig(
            enabled=True,
            duration_ms=1000,
            source=BackgroundSource(kind="video", path=str(intro)),
            source_interlaced=True,
        ),
    )
    interlaced_graph = _filter_graph(build_render_command("ffmpeg", interlaced_job))
    assert f"[2:v:0]bwdif=mode=0:parity=-1:deint=1,{SQUARE_PIXEL_SCALE}[2_v_0d];[2_v_0d]scale=" in interlaced_graph
    assert f"[1:v:0]bwdif=mode=1:parity=-1:deint=1,{SQUARE_PIXEL_SCALE},scale=320:180" in interlaced_graph


def test_background_filter_image_fit_cover_and_contain(tmp_path):
    cover = _filter_graph(build_render_command("ffmpeg", _image_job(tmp_path, "cover")))
    assert "force_original_aspect_ratio=increase" in cover
    assert "drawbox=color=#000000:t=fill" in cover

    contain = _filter_graph(
        build_render_command("ffmpeg", _image_job(tmp_path, "contain"))
    )
    assert "force_original_aspect_ratio=decrease" in contain
    for graph in (cover, contain):
        assert "overlay=x=floor((W-w)/2)+0:y=floor((H-h)/2)+0:format=rgb" in graph


def test_build_render_command_supports_solid_background(tmp_path):
    job = replace(
        _job(tmp_path),
        background_video_path=None,
        background_source=BackgroundSource(kind="solid", color="#123456"),
        include_audio=False,
    )

    command = build_render_command("ffmpeg", job)

    assert "lavfi" in command
    assert any("color=c=#123456:s=320x180:r=60" in part for part in command)
    # MP4 draws the colour in RGB so its BT.709 conversion is exact.
    assert any(part.startswith("color=c=#123456") and part.endswith(",format=rgb24") for part in command)
    filter_graph = command[command.index("-filter_complex") + 1]
    assert "[1:v:0]scale=320:180" in filter_graph


def test_build_render_command_supports_static_image_and_audio(tmp_path):
    image = tmp_path / "background.png"
    image.write_bytes(b"fake")
    audio = tmp_path / "song.flac"
    audio.write_bytes(b"fake")
    job = replace(
        _job(tmp_path),
        background_video_path=None,
        background_source=BackgroundSource(kind="image", path=str(image)),
        audio_path=audio,
    )

    command = build_render_command("ffmpeg", job)

    # 静态图只读一帧，缩放后由 loop 滤镜复用，不再每帧重新解码/缩放。
    assert command[command.index(str(image)) - 3 : command.index(str(image)) + 1] == [
        "-framerate", "60", "-i", str(image)
    ]
    assert "-loop" not in command
    filter_graph = command[command.index("-filter_complex") + 1]
    assert "format=rgb24,setsar=1,scale=iw:ih:out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709,loop=loop=-1:size=1,setpts=N,fps=60,trim=" in filter_graph
    assert "2:a:0?" in command


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 PATH 上的真实 ffmpeg")
@pytest.mark.parametrize("fit", ["cover", "contain"])
@pytest.mark.parametrize("fps", [60, 30000 / 1001])
def test_static_image_background_decoded_once_matches_legacy_frames(tmp_path, fit, fps):
    """一图流背景：解码一次 + loop 复用，与旧 ``-loop 1`` 逐帧解码输出逐帧一致。"""

    import subprocess

    from krok_helper.subtitle_render.domain.frame_rate import frame_rate_text

    ffmpeg = shutil.which("ffmpeg")
    image = tmp_path / "bg.png"
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "testsrc2=s=400x300:d=1", "-frames:v", "1", str(image)],
        check=True,
    )
    job = replace(
        _job(tmp_path),
        fps=fps,
        background_video_path=None,
        background_source=BackgroundSource(kind="image", path=str(image), image_fit=fit),
        include_audio=False,
    )
    duration = 1.5
    graph = background_scale_chain(job, duration).rstrip(";")
    rate = frame_rate_text(fps)
    legacy_graph = graph.replace("loop=loop=-1:size=1,setpts=N,", "")
    assert legacy_graph != graph

    def frames(inputs: list[str], filter_graph: str) -> list[str]:
        result = subprocess.run(
            [ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=16x16:d=1",
             *inputs, "-filter_complex", filter_graph, "-map", "[bg]", "-f", "framemd5", "-"],
            capture_output=True, text=True, check=True,
        )
        return [line for line in result.stdout.splitlines() if not line.startswith("#")]

    current = frames(background_input_args(job.background_source, job, duration), graph)
    legacy = frames(["-loop", "1", "-framerate", rate, "-i", str(image)], legacy_graph)

    assert len(current) == math.ceil(duration * fps - 1e-9)
    assert current == legacy


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 PATH 上的真实 ffmpeg")
@pytest.mark.parametrize("fit,placement,pattern", [
    ("contain", ImagePlacement(67, 52, 31, -9, "#294385"), "portrait"),
    ("cover", ImagePlacement(71, 100, -70, 65, "#294385"), "portrait"),
    ("contain", ImagePlacement(165, 73, -32, 81, "#294385"), "portrait"),
    ("cover", ImagePlacement(300, 0, 0, 0, "#294385"), "portrait"),
    ("contain", ImagePlacement(10, 100, 400, -40, "#294385"), "portrait"),
    ("cover", ImagePlacement(), "portrait"),
    ("contain", ImagePlacement(), "portrait"),
    ("contain", ImagePlacement(opacity_pct=68, base_color="#204060"), "transparent-edge"),
])
def test_adjusted_image_preview_matches_ffmpeg_composite(tmp_path, fit, placement, pattern):
    import subprocess
    from PyQt6.QtGui import QColor
    from krok_helper.subtitle_render.engine.export.render_job import OUTPUT_FORMAT_PNG_COMPOSITED
    from krok_helper.subtitle_render.frontend.properties.layout_preview import image_sample

    job = _image_job(tmp_path, fit)
    if pattern == "transparent-edge":
        # A hard edge next to invisible red must not acquire a halo when magnified.
        image = QImage(12, 12, QImage.Format.Format_RGBA8888)
        image.fill(QColor("#00ff0000"))
        for i in range(6):
            for j in range(12):
                image.setPixelColor(i, j, QColor("#0000ff"))
    else:
        image = QImage(117, 193, QImage.Format.Format_RGBA8888)
        image.fill(QColor("#8098eeca"))
    assert image.save(job.background_source.path)
    source = replace(job.background_source, image_placement=placement)
    job = replace(job, background_source=source, output_format=OUTPUT_FORMAT_PNG_COMPOSITED)
    _, preview, _ = image_sample(source, image, (job.width, job.height))
    preview = preview.convertToFormat(QImage.Format.Format_RGB888)
    expected = np.frombuffer(preview.constBits().asstring(preview.sizeInBytes()), np.uint8).astype(int)
    graph = background_scale_chain(job, 0.1).rstrip(";")
    result = subprocess.run(
        [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=black:s=16x16:d=1",
         *background_input_args(source, job, 0.1), "-filter_complex", graph, "-map", "[bg]",
         "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        capture_output=True, check=True, timeout=15,
    )
    actual = np.frombuffer(result.stdout, np.uint8)
    assert np.abs(actual - expected).max() <= 2


def _export_image_pair(job, source):
    import subprocess
    from krok_helper.subtitle_render.engine.export.render_job import OUTPUT_FORMAT_PNG_COMPOSITED

    job = replace(job, background_source=source, output_format=OUTPUT_FORMAT_PNG_COMPOSITED)
    graph = background_scale_chain(job, 0.1).rstrip(";")
    assert graph.index("overlay=") < graph.index("loop=loop=-1")
    raw = subprocess.run(
        [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=black:s=16x16:d=1",
         *background_input_args(source, job, 0.1), "-filter_complex", graph, "-map", "[bg]",
         "-frames:v", "2", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        capture_output=True, check=True, timeout=15,
    ).stdout
    first, second = np.frombuffer(raw, np.uint8).reshape(2, job.height, job.width, 3)
    np.testing.assert_array_equal(first, second)
    return first


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 PATH 上的真实 ffmpeg")
@pytest.mark.parametrize("fit,placement", [
    ("contain", ImagePlacement(rotation_deg=90)),
    ("cover", ImagePlacement(rotation_deg=-90)),
    ("cover", ImagePlacement(rotation_deg=33, blur_px=12, frost_pct=80)),
    ("contain", ImagePlacement(83, 65, 23, -11, "#293d5e", -23, 7, 43)),
    ("cover", ImagePlacement(107, 100, 7, 0, "#3255a8", 180, 12, 0)),
    ("cover", ImagePlacement(100, 0, 0, 0, "#3255a8", -18, 20, 100)),
    ("cover", ImagePlacement(brightness_pct=-25, contrast_pct=120, saturation_pct=0)),
    ("cover", ImagePlacement(overlay_color="#65adbf", overlay_pct=100)),
    ("cover", ImagePlacement(gradient_pct=84, gradient_color="#f42065", vignette_pct=67)),
    ("contain", ImagePlacement(bloom_pct=65, grain_pct=33, light_leak_pct=95, base_color="#1359ac")),
    ("cover", ImagePlacement(rotation_deg=-35, grain_pct=28, light_leak_pct=44, bloom_pct=39, blur_px=4)),
    *(pytest.param("cover", style, id=key) for key, style in IMAGE_EFFECT_PRESETS.items() if style.has_effects),
    ("contain", ImagePlacement(90, 68, -19, 14, "#243650", 21, 8, 43, brightness_pct=14,
                               contrast_pct=95, saturation_pct=178, vignette_pct=40, vignette_range_pct=80,
                               overlay_color="#142566", overlay_pct=35, gradient_pct=75,
                               gradient_direction="left", gradient_color="#ab4537", gradient_range_pct=52)),
])
def test_image_effects_match_export_and_leave_matte_clear(tmp_path, qtbot, fit, placement):
    from PyQt6.QtGui import QColor, QPainter
    from krok_helper.subtitle_render.frontend.preview.preview_graphics import PreviewGraphicsView
    from krok_helper.subtitle_render.frontend.properties.layout_preview import BackgroundStill

    job = _image_job(tmp_path, fit)
    image = QImage(240, 120, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#cc2233"))
    painter = QPainter(image)
    painter.fillRect(120, 0, 120, 120, QColor("#3a5aba"))
    painter.end()
    assert image.save(job.background_source.path)
    source = replace(job.background_source, image_placement=placement)
    first = _export_image_pair(job, source)
    base = QColor(placement.base_color).getRgb()[:3]
    if placement.opacity_pct == 0:
        assert (first == base).all()
    elif fit == "contain":
        assert (first[0, 0] == base).all()
    else:
        assert not (first == base).all(axis=2).any()
    if abs(placement.rotation_deg) == 90:
        top, bottom = first[50, 160], first[130, 160]
        if placement.rotation_deg < 0:
            top, bottom = bottom, top
        assert top[0] > top[2] and bottom[0] < bottom[2]
    if placement.rotation_deg == 33:
        assert first[10:40, 10:40, 0].std() > 4  # Fine grain on the flat half.
    elif placement.rotation_deg == 180:
        # The centred blue/red boundary at x=167 is soft and wider than a bilinear sample.
        assert 75 < first[90, 162, 0] < first[90, 172, 0] < 190
    if placement.overlay_pct == 100:
        assert (first == (0x65, 0xad, 0xbf)).all()
    if placement.saturation_pct == 0:
        assert (first == first[..., :1]).all()
        luma = 0xCC * .2126 + 0x22 * .7152 + 0x33 * .0722
        center = ((luma - 127.5) * placement.contrast_pct / 100 + 127.5) * (1 + placement.brightness_pct / 100)
        # The monochrome preset adds grain. Measure the tone over a flat patch.
        sample = first[82:98, 122:138, 0].mean() if placement.grain_pct else first[90, 130, 0]
        assert float(sample) == pytest.approx(center, abs=2)

    view = PreviewGraphicsView()
    qtbot.addWidget(view)
    view.set_output_size(job.width, job.height)
    view.set_background_source(source)
    qtbot.waitUntil(lambda: not view._image_item.pixmap().isNull(), timeout=10000)
    assert view._image_item.pos().isNull() and view._image_item.opacity() == 1
    assert view._image_item.transform().isIdentity()
    sample = BackgroundStill(view)
    sample.set_source(source)
    size = job.width, job.height
    qtbot.waitUntil(lambda: sample.at(0, size) is not None, timeout=10000)
    for preview in (view._image_item.pixmap().toImage(), sample.at(0, size)[1]):
        rgb = preview.convertToFormat(QImage.Format.Format_RGB888)
        pixels = np.frombuffer(rgb.constBits().asstring(rgb.sizeInBytes()), np.uint8).reshape(first.shape)
        np.testing.assert_array_equal(first, pixels)
    sample.stop()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 PATH 上的真实 ffmpeg")
def test_atmosphere_retains_edges_and_limits_light_to_visible_pixels(tmp_path):
    from PyQt6.QtGui import QColor, QPainter

    job = _image_job(tmp_path, "cover")
    image = QImage(job.width, job.height, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#303030"))
    painter = QPainter(image)
    painter.fillRect(160, 60, 60, 60, QColor("#ffffff"))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    painter.fillRect(4, 4, 20, 20, QColor("transparent"))
    painter.end()
    assert image.save(job.background_source.path)

    def frame(**params):
        p = ImagePlacement(**params, base_color="#123456")
        pixels = _export_image_pair(job, replace(job.background_source, image_placement=p))
        assert tuple(pixels[10, 10]) == (18, 52, 86)
        return pixels

    # FFmpeg can round an opaque channel down by one even without effects.
    # Check unchanged pixels against the same image exported without filters.
    plain = frame()
    np.testing.assert_allclose(plain[90, [80, 160], 0], [48, 255], atol=1)
    glow = frame(bloom_pct=80)
    assert glow[90, 157, 0] > 60 and glow[90, 80, 0] == plain[90, 80, 0]
    assert glow[90, 160, 0] == plain[90, 160, 0]
    grain = frame(grain_pct=70)
    assert grain[30:120, 40:100, 0].std() > 6
    assert grain[90, 160, 0] > 220 and grain[90, 159, 0] < 85  # no diffusion
    leak = frame(light_leak_pct=90)
    assert leak[60, 10, 0] > leak[60, 10, 2] + 50 and leak[60, -10, 0] == plain[60, -10, 0]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 PATH 上的真实 ffmpeg")
@pytest.mark.parametrize("direction", ["up", "down", "left", "right"])
def test_image_gradient_uses_canvas_edges_and_keeps_alpha(tmp_path, direction):
    from PyQt6.QtGui import QColor, QPainter

    job = _image_job(tmp_path, "cover")
    image = QImage(401, 251, QImage.Format.Format_RGBA8888)
    image.fill(QColor("#80ffffff"))
    painter = QPainter(image)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    painter.fillRect(165, 90, 70, 70, QColor("transparent"))
    painter.end()
    assert image.save(job.background_source.path)
    settings = ImagePlacement(scale_pct=133, offset_x_px=13, offset_y_px=-5, base_color="#163250",
                              gradient_color="#ff0000", gradient_pct=100, gradient_range_pct=40,
                              gradient_direction=direction)
    frame = _export_image_pair(job, replace(job.background_source, image_placement=settings))
    np.testing.assert_array_equal(frame[job.height // 2, job.width // 2], [22, 50, 80])
    # At 50% source alpha the strongest edge is half red, the opposite edge half white.
    line = frame[:, 9] if direction in ("up", "down") else frame[9]
    if direction in ("up", "left"):
        line = line[::-1]
    np.testing.assert_allclose(line[0], [139, 153, 168], atol=2)
    np.testing.assert_array_equal(line[0], line[len(line) // 2])
    assert 80 < line[4 * len(line) // 5, 1] < 100
    np.testing.assert_allclose(line[-1], [139, 25, 40], atol=2)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 PATH 上的真实 ffmpeg")
def test_image_vignette_strength_and_range(tmp_path):
    from PyQt6.QtGui import QColor

    job = _image_job(tmp_path, "cover")
    image = QImage(32, 32, QImage.Format.Format_RGB32)
    image.fill(QColor("#cccccc"))
    assert image.save(job.background_source.path)

    def render(strength, extent):
        placement = ImagePlacement(vignette_pct=strength, vignette_range_pct=extent)
        return _export_image_pair(job, replace(job.background_source, image_placement=placement))[..., 0]

    plain = render(0, 100)
    np.testing.assert_allclose(plain, 204, atol=1)
    narrow, wide, strong = render(50, 20), render(50, 100), render(100, 100)
    assert int(narrow[0, 0]) == pytest.approx(102, abs=6)
    assert strong[0, 0] <= 4
    assert strong[0, 160] < wide[0, 160] < narrow[0, 160] == plain[0, 160]
    assert strong[90, 160] == wide[90, 160] == narrow[90, 160] == plain[90, 160]
    np.testing.assert_allclose(strong, strong[::-1, ::-1], atol=1)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 PATH 上的真实 ffmpeg")
def test_filtered_preview_uses_latest_edit_and_discarded_results_cannot_replace_reset(tmp_path, qtbot):
    from PyQt6.QtGui import QColor
    from krok_helper.subtitle_render.frontend.preview.preview_graphics import PreviewGraphicsView

    source = _image_job(tmp_path, "cover").background_source
    image = QImage(320, 180, QImage.Format.Format_RGB32)
    image.fill(QColor("#159a51"))
    assert image.save(source.path)
    view = PreviewGraphicsView()
    qtbot.addWidget(view)
    view.set_output_size(320, 180)
    for angle in (10, 35, 50):
        view.set_background_source(replace(source, image_placement=ImagePlacement(
            rotation_deg=angle, opacity_pct=0, base_color=f"#{angle:02x}3355")))
    view.set_output_size(400, 200)

    def latest():
        result = view._image_item.pixmap().toImage()
        return result.width() == 400 and result.pixelColor(5, 5).name() == "#323355"

    qtbot.waitUntil(latest, timeout=10000)
    view.set_background_source(replace(source, image_placement=ImagePlacement(blur_px=30, opacity_pct=0)))
    view.set_background_source(source)
    qtbot.wait(200)
    assert view._image_item.pixmap().toImage().pixelColor(5, 5).name() == "#159a51"


@pytest.mark.parametrize("kind", ["video", "solid", "image"])
def test_image_filters_do_not_affect_video_solid_or_transparent_export(tmp_path, kind):
    from krok_helper.subtitle_render.engine.export.render_job import OUTPUT_FORMAT_PNG_TRANSPARENT

    job = _job(tmp_path, include_audio=False)
    source = BackgroundSource(kind=kind, path=str(job.background_video_path))
    job = replace(job, background_source=source, background_video_path=None)
    if kind == "image":
        job = replace(job, output_format=OUTPUT_FORMAT_PNG_TRANSPARENT)
    filtered = replace(source, image_placement=ImagePlacement(
        rotation_deg=23, blur_px=9, frost_pct=60, brightness_pct=25, contrast_pct=42,
        bloom_pct=70, grain_pct=55, light_leak_pct=90, breath_pct=3, drift_pct=4, light_flow_pct=85,
        saturation_pct=50, vignette_pct=60, overlay_pct=85, gradient_pct=75))
    assert filtered.has_image_effects == (kind == "image")
    assert background_scale_chain(job, 1) == background_scale_chain(replace(job, background_source=filtered), 1)


def test_sequence_ignores_still_only_effects_but_keeps_existing_filters(tmp_path):
    source = BackgroundSource(kind="image_sequence", path=str(tmp_path / "frame_%04d.png"),
                              image_placement=ImagePlacement(blur_px=7, rotation_deg=21))
    job = replace(_job(tmp_path), background_video_path=None, background_source=source)
    placement = replace(source.image_placement, bloom_pct=55, grain_pct=80, light_leak_pct=77,
                        breath_pct=4, drift_pct=3, light_flow_pct=80)
    updated = replace(job, background_source=replace(source, image_placement=placement))
    assert background_scale_chain(job, 2) == background_scale_chain(updated, 2)
    assert "gblur" in background_scale_chain(updated, 2)


def test_build_render_command_supports_image_sequence(tmp_path):
    first = tmp_path / "frame_%04d.png"
    job = replace(
        _job(tmp_path),
        background_video_path=None,
        background_source=BackgroundSource(
            kind="image_sequence", path=str(first), source_fps=24
        ),
        include_audio=False,
    )

    command = build_render_command("ffmpeg", job)

    assert command[command.index(str(first)) - 7 : command.index(str(first)) + 1] == [
        "-stream_loop", "-1", "-framerate", "24", "-start_number", "0", "-i", str(first)
    ]


@pytest.mark.parametrize(
    ("source_fps", "framerate_text"),
    [
        (0.5, "1/2"),
        (23.976, "2997/125"),
        (29.97, "2997/100"),
        (float(Fraction(1, 30)), "1/30"),
    ],
)
def test_build_render_command_keeps_fractional_sequence_fps(
    tmp_path, source_fps, framerate_text
):
    """小数/分数源帧率以精确有理数传给 image2，不被截断成整数。"""

    first = tmp_path / "frame_%04d.png"
    job = replace(
        _job(tmp_path),
        background_video_path=None,
        background_source=BackgroundSource(
            kind="image_sequence", path=str(first), source_fps=source_fps
        ),
        include_audio=False,
    )

    command = build_render_command("ffmpeg", job)

    assert command[command.index(str(first)) - 7 : command.index(str(first)) + 1] == [
        "-stream_loop", "-1", "-framerate", framerate_text,
        "-start_number", "0", "-i", str(first),
    ]
    # 重采样边界对齐预览：图片序列链必须带 round=up（见真 ffmpeg 集成测试）。
    graph = command[command.index("-filter_complex") + 1]
    assert "fps=60:round=up," in graph


def test_background_resample_filter_rounds_only_image_sequences(tmp_path):
    from krok_helper.subtitle_render.engine.export.export_command import (
        background_resample_filter,
    )

    job = _job(tmp_path)

    assert background_resample_filter(job, "image_sequence") == "fps=60:round=up"
    assert background_resample_filter(job, "video") == "fps=60"
    assert background_resample_filter(job, "image") == "fps=60"
    assert background_resample_filter(job, "solid") == "fps=60"


def test_background_resample_filter_keeps_fractional_output_rate(tmp_path):
    from krok_helper.subtitle_render.engine.export.export_command import (
        background_resample_filter,
    )

    job = replace(_job(tmp_path), fps=30000 / 1001)

    assert background_resample_filter(job, "image_sequence") == "fps=30000/1001:round=up"


def test_roll_segment_input_args_keeps_fractional_sequence_fps(tmp_path):
    from krok_helper.subtitle_render.domain.roll import RollSegmentConfig
    from krok_helper.subtitle_render.engine.export.export_command import (
        roll_segment_input_args,
    )

    pattern = tmp_path / "frame_%04d.png"
    job = _job(tmp_path)
    config = RollSegmentConfig(
        source=BackgroundSource(
            kind="image_sequence", path=str(pattern), source_fps=0.5
        )
    )

    args = roll_segment_input_args(config, job, 4.0)

    anchor = args.index(str(pattern))
    assert args[anchor - 7 : anchor + 1] == [
        "-stream_loop", "-1", "-framerate", "1/2", "-start_number", "0", "-i", str(pattern)
    ]


def test_build_render_command_escapes_literal_percent_in_sequence_path(tmp_path):
    """目录名里的字面 % 会破坏 image2 的 snprintf 展开，只保留编号模板。"""

    sequence_dir = tmp_path / "100%Love"
    sequence_dir.mkdir()
    pattern = sequence_dir / "frame_%04d.png"
    job = replace(
        _job(tmp_path),
        background_video_path=None,
        background_source=BackgroundSource(
            kind="image_sequence", path=str(pattern), source_fps=24
        ),
        include_audio=False,
    )

    command = build_render_command("ffmpeg", job)

    input_index = command.index("-i", command.index("-start_number")) + 1
    assert command[input_index].endswith(os.path.join("100%%Love", "frame_%04d.png"))
    assert "%04d" in command[input_index]


def test_build_render_command_honors_cpu_quality_settings(tmp_path):
    job = replace(_job(tmp_path), crf=23, preset="slow")

    command = build_render_command("ffmpeg", job)

    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-preset") + 1] == "slow"
    assert command[command.index("-crf") + 1] == "23"


@pytest.mark.parametrize("mode,option", [
    ("cpu", "-threads"), ("nvenc", "-surfaces"), ("qsv", "-async_depth"),
])
def test_build_render_command_maps_encoding_parallelism(tmp_path, mode, option):
    command = build_render_command("ffmpeg", replace(_job(tmp_path), encoder_mode=mode,
                                                     encoding_parallelism=8))
    assert command[command.index(option) + 1] == "8"


def test_build_render_command_rejects_invalid_encoding_parallelism(tmp_path):
    with pytest.raises(ProcessingError, match="编码并行度"):
        build_render_command("ffmpeg", replace(_job(tmp_path), encoding_parallelism=65))


def test_build_render_command_honors_hevc_codec(tmp_path):
    job = replace(_job(tmp_path), codec="hevc")
    command = build_render_command("ffmpeg", job)
    assert command[command.index("-c:v") + 1] == "libx265"
    assert command[command.index("-tag:v") + 1] == "hvc1"


def test_build_render_command_rejects_bad_codec(tmp_path):
    with pytest.raises(ProcessingError, match="视频编码"):
        build_render_command("ffmpeg", replace(_job(tmp_path), codec="av1"))


def test_build_render_command_honors_nvenc_encoder(tmp_path):
    job = replace(_job(tmp_path), encoder_mode="nvenc", crf=20)

    command = build_render_command("ffmpeg", job)

    assert command[command.index("-c:v") + 1] == "h264_nvenc"
    assert command[command.index("-preset") + 1] == "p5"
    # NVENC adds 5.5 so the shared value means about the CPU encoders' quality.
    assert command[command.index("-cq") + 1] == "25.5"
    assert "-crf" not in command


def test_build_render_command_preview_taps_composited_stream(tmp_path):
    preview = tmp_path / "frame.jpg"
    command = build_render_command("ffmpeg", _job(tmp_path), preview_image_path=preview)

    filter_graph = command[command.index("-filter_complex") + 1]
    # 合成后的 [v] split 出编码路 + 降频缩宽的预览路
    assert "[v]split=2[venc][vpin]" in filter_graph
    assert "[vpin]fps=" in filter_graph and "[vprev]" in filter_graph
    assert command[command.index("-map") + 1] == "[venc]"
    # 预览输出：image2 持续覆盖 + 原子写，且排在主输出之后
    assert command[-1] == str(preview)
    assert command.index(str(_job(tmp_path).output_path)) < command.index("[vprev]")
    assert "-update" in command and "-atomic_writing" in command
    assert command[command.index("-q:v") + 1] == "2"


def test_build_render_command_preview_defaults_to_640_for_wide_output(tmp_path):
    preview = tmp_path / "frame.jpg"
    job = replace(_job(tmp_path), width=1920, height=1080)

    command = build_render_command("ffmpeg", job, preview_image_path=preview)

    filter_graph = command[command.index("-filter_complex") + 1]
    assert "[vpin]fps=2,scale=640:-2[vprev]" in filter_graph
    assert command[command.index("-s:v") + 1] == "1920x1080"


@pytest.mark.parametrize(
    ("requested_width", "expected_width"),
    [(900, 900), (100, 320), (4000, 1920)],
)
def test_build_render_command_preview_clamps_requested_width(
    tmp_path, requested_width, expected_width
):
    preview = tmp_path / "frame.jpg"
    job = replace(_job(tmp_path), width=1920, height=1080)

    command = build_render_command(
        "ffmpeg",
        job,
        preview_image_path=preview,
        preview_width=requested_width,
    )

    filter_graph = command[command.index("-filter_complex") + 1]
    assert f"[vpin]fps=2,scale={expected_width}:-2[vprev]" in filter_graph
    assert command[command.index("-s:v") + 1] == "1920x1080"


def test_build_render_command_without_preview_keeps_single_output(tmp_path):
    job = _job(tmp_path)
    command = build_render_command("ffmpeg", job)
    assert command[-1] == str(job.output_path)
    assert "split=2" not in command[command.index("-filter_complex") + 1]


def test_frame_count_ceil():
    assert _frame_count(1000, 60) == 60
    assert _frame_count(1001, 60) == 61


class _CollectStdin:
    def __init__(self):
        self.data = bytearray()

    def write(self, payload):
        self.data += payload

    def close(self):
        return None


class _CollectProcess:
    def __init__(self):
        self.stdin = _CollectStdin()


def test_render_job_validation_requires_subtitles(tmp_path):
    job = RenderJob(
        track=TimingTrack(),
        style=Style(),
        background_video_path=tmp_path / "bg.mp4",
        output_path=tmp_path / "out.mp4",
    )
    with pytest.raises(ProcessingError):
        build_render_command("ffmpeg", job)


def test_render_job_validation_rejects_bad_encoder_settings(tmp_path):
    with pytest.raises(ProcessingError, match="CRF"):
        build_render_command("ffmpeg", replace(_job(tmp_path), crf=99))
    with pytest.raises(ProcessingError, match="编码器"):
        build_render_command("ffmpeg", replace(_job(tmp_path), encoder_mode="bad"))
    with pytest.raises(ProcessingError, match="preset"):
        build_render_command("ffmpeg", replace(_job(tmp_path), preset="turbo"))


def test_render_cancel_removes_incomplete_output(monkeypatch, tmp_path):
    job = _job(tmp_path)
    job.output_path.write_bytes(b"partial")

    class FakeStdin:
        def write(self, _data):
            return None

        def close(self):
            return None

    class FakeProcess:
        def __init__(self):
            self.stdin = FakeStdin()
            self.stdout = []
            self.returncode = None
            self.terminated = False

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            if self.returncode is None:
                self.returncode = 0
            return self.returncode

    fake_process = FakeProcess()
    monkeypatch.setattr(renderer, "find_tool", lambda _name, _ffmpeg_dir=None: "ffmpeg")
    monkeypatch.setattr(renderer.subprocess, "Popen", lambda *args, **kwargs: fake_process)

    with pytest.raises(ExportCancelled):
        render_subtitle_video(job, should_cancel=lambda: True)

    assert fake_process.terminated is True
    assert not job.output_path.exists()


def test_render_cancel_before_writing_skips_writer_startup(monkeypatch, tmp_path):
    """写帧前已被取消时，不得再拉起 Skia 写帧器（sidecar configure）。"""
    job = replace(_job(tmp_path), duration_ms=30_000)
    job.output_path.write_bytes(b"partial")

    class FakeStdin:
        def write(self, _data):
            return None

        def close(self):
            return None

    class FakeProcess:
        def __init__(self):
            self.stdin = FakeStdin()
            self.stdout = []
            self.returncode = None
            self.terminated = False

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            if self.returncode is None:
                self.returncode = 0
            return self.returncode

    fake_process = FakeProcess()
    monkeypatch.setattr(renderer, "find_tool", lambda _name, _ffmpeg_dir=None: "ffmpeg")
    monkeypatch.setattr(renderer.subprocess, "Popen", lambda *args, **kwargs: fake_process)
    monkeypatch.setattr(
        renderer,
        "_write_frames_skia",
        lambda *args, **kwargs: pytest.fail("_write_frames_skia 不应在取消后被调用"),
    )

    with pytest.raises(ExportCancelled):
        render_subtitle_video(job, should_cancel=lambda: True)

    assert fake_process.terminated is True
    assert not job.output_path.exists()


def test_render_rejects_output_that_is_the_background_video(tmp_path):
    """导出名和背景视频同名时必须提前报错，且绝不能删掉那个源文件。"""

    background = tmp_path / "song.mp4"
    background.write_bytes(b"source-video-bytes")
    job = replace(_job(tmp_path), background_video_path=background, output_path=background)

    with pytest.raises(ProcessingError, match="不能覆盖素材本身"):
        render_subtitle_video(job)

    assert background.read_bytes() == b"source-video-bytes"


def test_render_rejects_output_that_is_the_separate_audio(tmp_path):
    audio = tmp_path / "vocal.wav"
    audio.write_bytes(b"source-audio-bytes")
    job = replace(
        _job(tmp_path),
        background_source=BackgroundSource(kind="solid", color="#000000"),
        background_video_path=None,
        audio_path=audio,
        output_path=audio,
    )

    with pytest.raises(ProcessingError, match="不能覆盖素材本身"):
        render_subtitle_video(job)

    assert audio.read_bytes() == b"source-audio-bytes"


def test_output_input_check_ignores_filename_case(tmp_path):
    """Windows 上大小写不同仍是同一个文件，别放过去。"""

    background = tmp_path / "song.mp4"
    background.write_bytes(b"source-video-bytes")
    job = replace(
        _job(tmp_path),
        background_video_path=background,
        output_path=tmp_path / "SONG.MP4",
    )

    if os.path.normcase("A") == "A":  # 大小写敏感的文件系统上这条不成立
        pytest.skip("case-sensitive filesystem")
    with pytest.raises(ProcessingError, match="不能覆盖素材本身"):
        render_subtitle_video(job)


def test_incomplete_output_cleanup_never_deletes_a_source_file(tmp_path):
    """最后一道闸：清理半成品时撞上素材路径要跳过，不是照删不误。"""

    background = tmp_path / "song.mp4"
    background.write_bytes(b"source-video-bytes")
    job = replace(_job(tmp_path), background_video_path=background, output_path=background)
    logs: list[str] = []

    renderer._remove_incomplete_output(job, logs.append)

    assert background.read_bytes() == b"source-video-bytes"
    assert any("跳过清理" in line for line in logs)


def test_incomplete_output_cleanup_still_removes_a_real_half_written_file(tmp_path):
    job = _job(tmp_path)
    job.output_path.write_bytes(b"partial")
    logs: list[str] = []

    renderer._remove_incomplete_output(job, logs.append)

    assert not job.output_path.exists()
    assert any("已清理未完成的输出文件" in line for line in logs)


# ---------------------------------------------------------------------------
# A2 方案 B：多条分离带
# ---------------------------------------------------------------------------


class _FakeRenderStdin:
    def __init__(self):
        self.data = bytearray()
        self.closed = False

    def write(self, payload):
        self.data += payload

    def close(self):
        self.closed = True


class _FakeRenderProcess:
    def __init__(self, output_path: Path):
        self.output_path = output_path
        self.stdin = _FakeRenderStdin()
        self.stdout = []
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            self.output_path.write_bytes(b"ok")
            self.returncode = 0
        return self.returncode


@pytest.mark.parametrize("low_priority", [False, True], ids=["normal", "low"])
def test_export_priority_follows_the_users_choice(monkeypatch, tmp_path, low_priority):
    """Exports keep normal priority unless the user chose low priority export."""
    job = replace(_job(tmp_path), width=2, height=2, fps=2, duration_ms=1_000,
                  include_audio=False, low_priority=low_priority)
    ffmpeg = _FakeRenderProcess(job.output_path)
    lowered: list[object] = []
    factories: list[object] = []

    def capture_frames(*_args, process_factory, **_kwargs):
        factories.append(process_factory)
        return iter(())

    monkeypatch.setattr(renderer, "find_tool", lambda *_args, **_kwargs: "ffmpeg")
    monkeypatch.setattr(renderer.subprocess, "Popen", lambda *_args, **_kwargs: ffmpeg)
    monkeypatch.setattr(renderer, "lower_process_priority", lowered.append)
    monkeypatch.setattr(renderer, "iter_native_rgba_frames_at_times", capture_frames)
    monkeypatch.setattr(renderer, "_write_frames_skia", _REAL_WRITE_FRAMES_SKIA)

    with pytest.raises(Exception):
        render_subtitle_video(job)  # no frames reach FFmpeg; only the launches matter
    assert lowered == ([ffmpeg] if low_priority else [])
    [factory] = factories
    assert factory.keywords["low_priority"] is low_priority


def test_render_drains_ffmpeg_output_while_writing_frames(monkeypatch, tmp_path):
    job = replace(
        _job(tmp_path),
        width=2,
        height=2,
        fps=2,
        duration_ms=1000,
    )
    fake_process = _FakeRenderProcess(job.output_path)
    drain_started = threading.Event()
    allow_drain_to_finish = threading.Event()

    def fake_drain(_process, _logger, _output_tail=None, _monitor=None):
        drain_started.set()
        assert allow_drain_to_finish.wait(timeout=1.0)

    def fake_write_frames_single(
        process,
        _job,
        total_frames,
        _renderer_path,
        _should_cancel,
        _on_progress,
        _logger=None,
    ):
        assert drain_started.wait(timeout=1.0)
        process.stdin.write(b"p" * (_job.width * _job.height * 4 * total_frames))
        allow_drain_to_finish.set()

    monkeypatch.setattr(renderer, "find_tool", lambda _name, _ffmpeg_dir=None: "ffmpeg")
    monkeypatch.setattr(renderer, "_drain_process_output", fake_drain)
    monkeypatch.setattr(renderer, "_write_frames_skia", fake_write_frames_single)
    monkeypatch.setattr(renderer.subprocess, "Popen", lambda *args, **kwargs: fake_process)

    assert render_subtitle_video(job) == job.output_path
    assert not fake_process.terminated


def test_hardware_stall_watchdog_switches_to_cpu_encoder(monkeypatch, tmp_path):
    """monitor.stall_action=restart_cpu 必须走完整“杀 ffmpeg→切 CPU 编码”链。"""

    job = replace(
        _job(tmp_path),
        width=2,
        height=2,
        fps=2,
        duration_ms=1000,
        gpu_export_enabled=False,
        encoder_mode="nvenc",
        codec="h264",
    )
    processes = [_FakeRenderProcess(job.output_path), _FakeRenderProcess(job.output_path)]
    logs: list[str] = []
    calls: list[str] = []
    monitor = progress_watchdog_module.ExportProgressMonitor(logger=logs.append)
    progress_watchdog_module.set_active_export_monitor(monitor)
    monitor._stall_action = "restart_cpu"  # noqa: SLF001 — simulate watchdog verdict

    def fake_single(
        process,
        active_job,
        total,
        _renderer_path,
        _should_cancel,
        _on_progress,
        _logger=None,
    ):
        calls.append(active_job.encoder_mode)
        if active_job.encoder_mode != "cpu":
            raise BrokenPipeError("simulated hardware encoder stall")
        process.stdin.write(b"p" * (active_job.width * active_job.height * 4 * total))

    monkeypatch.setattr(renderer, "find_tool", lambda *_a, **_k: "ffmpeg")
    monkeypatch.setattr(renderer, "_write_frames_skia", fake_single)
    monkeypatch.setattr(
        renderer.subprocess, "Popen", lambda *_a, **_k: processes.pop(0)
    )
    try:
        assert render_subtitle_video(job, logger=logs.append) == job.output_path
    finally:
        progress_watchdog_module.clear_active_export_monitor(monitor)
        monitor.stop()

    assert calls == ["nvenc", "cpu"]
    assert any("硬件编码器长时间没有消费新帧" in line for line in logs)
    assert any("libx264" in line for line in logs)


@pytest.mark.parametrize("mode,encoder,error", [
    ("amf", "h264_amf", "CreateComponent failed with error AMF_OUT_OF_MEMORY"),
    ("videotoolbox", "h264_videotoolbox", "Cannot create compression session: -12915"),
])
def test_render_retries_hardware_initialization_failure_with_cpu(monkeypatch, tmp_path, mode, encoder, error):
    """模拟硬编初始化失败后从头使用 CPU 重试，并使用保存的质量值。"""
    job = replace(
        _job(tmp_path),
        width=2,
        height=2,
        fps=2,
        duration_ms=1_000,
        gpu_export_enabled=False,
        encoder_mode=mode,
        crf=22,
        bitrate_mbps=35,
    )
    failed = _FakeRenderProcess(job.output_path)
    failed.returncode = 1
    failed.stdout = [f"[{encoder}] {error}\n".encode()]
    succeeded = _FakeRenderProcess(job.output_path)
    processes = [failed, succeeded]
    commands: list[list[str]] = []
    logs: list[str] = []

    def fake_popen(command, **_kwargs):
        commands.append(command)
        return processes.pop(0)

    def fake_writer(process, active_job, total, *_args):
        process.stdin.write(b"p" * (active_job.width * active_job.height * 4 * total))

    monkeypatch.setattr(renderer, "find_tool", lambda *_args, **_kwargs: "ffmpeg")
    monkeypatch.setattr(renderer, "_write_frames_skia", fake_writer)
    monkeypatch.setattr(renderer.subprocess, "Popen", fake_popen)

    assert render_subtitle_video(job, logger=logs.append) == job.output_path
    assert encoder in commands[0]
    assert "libx264" in commands[1]
    # CPU 重试使用保存的 CRF 22，命令中没有平均码率参数。
    assert commands[1][commands[1].index("-crf") + 1] == "22"
    assert "-b:v" not in commands[1]
    if mode == "videotoolbox":
        assert commands[0][commands[0].index("-b:v") + 1] == "35000000"
        assert any("平均码率 35 Mbps" in message for message in logs)
    assert any("已自动切换 CPU 编码" in message for message in logs)
    assert any("进度会重新从 0 开始" in message for message in logs)


@pytest.mark.parametrize("mode,encoder", [
    ("amf", "h264_amf"), ("videotoolbox", "h264_videotoolbox"),
])
def test_render_retries_hardware_broken_pipe_with_cpu(monkeypatch, tmp_path, mode, encoder):
    """硬编初始化失败并导致写帧断管时，从头使用 CPU 重试。"""
    class _BrokenHardwareStdin(_FakeRenderStdin):
        def write(self, _payload):
            raise BrokenPipeError("hardware encoder exited during initialization")

    job = replace(
        _job(tmp_path),
        width=2,
        height=2,
        fps=2,
        duration_ms=1_000,
        gpu_export_enabled=False,
        encoder_mode=mode,
    )
    failed = _FakeRenderProcess(job.output_path)
    failed.stdin = _BrokenHardwareStdin()
    failed.returncode = 1
    failed.stdout = [f"[{encoder}] Error while opening encoder\n".encode()]
    succeeded = _FakeRenderProcess(job.output_path)
    processes = [failed, succeeded]
    commands: list[list[str]] = []

    def fake_popen(command, **_kwargs):
        commands.append(command)
        return processes.pop(0)

    def fake_writer(process, active_job, total, *_args):
        process.stdin.write(b"p" * (active_job.width * active_job.height * 4 * total))

    monkeypatch.setattr(renderer, "find_tool", lambda *_args, **_kwargs: "ffmpeg")
    monkeypatch.setattr(renderer, "_write_frames_skia", fake_writer)
    monkeypatch.setattr(renderer.subprocess, "Popen", fake_popen)

    assert render_subtitle_video(job) == job.output_path
    assert encoder in commands[0]
    assert "libx264" in commands[1]


def test_amf_retry_filter_rejects_unrelated_ffmpeg_failure():
    command = ["ffmpeg", "-c:v", "h264_amf", "out.mp4"]
    assert renderer._should_retry_encoder_with_cpu(
        command, deque(["No space left on device"])
    ) is False
    assert renderer._should_retry_encoder_with_cpu(
        command, deque(["Error while opening encoder"])
    ) is True
    assert renderer._should_retry_encoder_with_cpu(
        ["ffmpeg", "-c:v", "libx264", "out.mp4"],
        deque(["Error while opening encoder"]),
    ) is False


@pytest.mark.parametrize("codec", ["h264", "hevc"])
def test_videotoolbox_retry_filter_rejects_unrelated_failure(codec):
    """VideoToolbox 初始化失败时回退 CPU，磁盘写满时不回退。"""
    command = ["ffmpeg", "-c:v", f"{codec}_videotoolbox", "out.mp4"]
    for error in (
        "Cannot create compression session: -12915",
        "The hardware encoder may be busy, or not supported",
        "Error setting bitrate property: -12900",
        f"Unknown encoder '{codec}_videotoolbox'",
    ):
        assert renderer._should_retry_encoder_with_cpu(command, deque([error]))
    assert not renderer._should_retry_encoder_with_cpu(command, deque(["No space left on device"]))


@pytest.mark.parametrize("codec", ["h264", "hevc"])
def test_videotoolbox_command_uses_explicit_bitrate(tmp_path, codec):
    """4K/120fps 导出命令使用任务指定的 25 Mbps，且不包含质量值参数。"""
    job = replace(_job(tmp_path), encoder_mode="videotoolbox", codec=codec,
                  width=3840, height=2160, fps=120, crf=18, bitrate_mbps=25)
    command = build_render_command("ffmpeg", job, duration_ms=1000)
    assert command[command.index("-b:v") + 1] == "25000000"
    assert "-q:v" not in command and "-crf" not in command


@pytest.mark.parametrize("bitrate", [0, 2001])
def test_validate_job_rejects_invalid_average_bitrate(tmp_path, bitrate):
    """直接构造的任务使用 0 或 2001 Mbps 时，导出前校验报错。"""
    job = replace(_job(tmp_path), encoder_mode="videotoolbox", bitrate_mbps=bitrate)
    with pytest.raises(ProcessingError, match="平均码率"):
        validate_render_job(job)


def test_encoder_retry_filter_covers_nvenc_and_qsv_init_failures():
    nvenc_command = ["ffmpeg", "-c:v", "h264_nvenc", "out.mp4"]
    # 无 N 卡 / 驱动缺失：ffmpeg -encoders 名单里有 nvenc 但运行时初始化失败。
    assert renderer._should_retry_encoder_with_cpu(
        nvenc_command, deque(["Cannot load nvcuda.dll"])
    ) is True
    assert renderer._should_retry_encoder_with_cpu(
        nvenc_command,
        deque(["The minimum required Nvidia driver for nvenc is 522.25 or newer"]),
    ) is True
    assert renderer._should_retry_encoder_with_cpu(
        nvenc_command,
        deque(
            [
                "[h264_nvenc @ ...] OpenEncodeSessionEx failed: "
                "out of memory (10)"
            ]
        ),
    ) is True
    qsv_command = ["ffmpeg", "-c:v", "hevc_qsv", "out.mp4"]
    assert renderer._should_retry_encoder_with_cpu(
        qsv_command, deque(["Error initializing an MFX session: -5"])
    ) is True
    # 与硬编无关的失败不重试（磁盘满等在两条路径下都白跑第二遍）。
    assert renderer._should_retry_encoder_with_cpu(
        nvenc_command, deque(["av_interleaved_write_fd: No space left on device"])
    ) is False


def test_render_retries_nvenc_broken_pipe_with_cpu(monkeypatch, tmp_path):
    class _BrokenNvencStdin(_FakeRenderStdin):
        def write(self, _payload):
            raise BrokenPipeError("nvenc exited during initialization")

    job = replace(
        _job(tmp_path),
        width=2,
        height=2,
        fps=2,
        duration_ms=1_000,
        gpu_export_enabled=False,
        encoder_mode="nvenc",
    )
    failed = _FakeRenderProcess(job.output_path)
    failed.stdin = _BrokenNvencStdin()
    failed.returncode = 1
    failed.stdout = [b"[h264_nvenc @ ...] Cannot load nvcuda.dll\n"]
    succeeded = _FakeRenderProcess(job.output_path)
    processes = [failed, succeeded]
    commands: list[list[str]] = []
    logs: list[str] = []

    def fake_popen(command, **_kwargs):
        commands.append(command)
        return processes.pop(0)

    def fake_writer(process, active_job, total, *_args):
        process.stdin.write(b"p" * (active_job.width * active_job.height * 4 * total))

    monkeypatch.setattr(renderer, "find_tool", lambda *_args, **_kwargs: "ffmpeg")
    monkeypatch.setattr(renderer, "_write_frames_skia", fake_writer)
    monkeypatch.setattr(renderer.subprocess, "Popen", fake_popen)

    assert render_subtitle_video(job, logger=logs.append) == job.output_path
    assert "h264_nvenc" in commands[0]
    assert "libx264" in commands[1]
    assert any("已自动切换 CPU 编码" in message for message in logs)


def test_ffmpeg_failure_hint_translates_common_markers():
    assert "磁盘空间不足" in renderer._ffmpeg_failure_hint(
        deque(["av_interleaved_write_fd: No space left on device"])
    )
    assert "占用" in renderer._ffmpeg_failure_hint(
        deque(["out.mp4: Permission denied"])
    )
    assert "素材" in renderer._ffmpeg_failure_hint(
        deque(["bg.mp4: No such file or directory"])
    )
    # 未命中已知标记时不再返回空串：附上 ffmpeg 原始输出末尾，让「裸 32」
    # 类失败也能从错误弹窗里看到 ffmpeg 的真实死因。
    assert "some unrelated warning" in renderer._ffmpeg_failure_hint(
        deque(["some unrelated warning"])
    )
    # 一字不输出（进程被系统/杀软强制终止）也要给出可行动的解释。
    assert "未输出任何错误信息" in renderer._ffmpeg_failure_hint(deque([]))


def test_render_failure_message_includes_translated_hint(monkeypatch, tmp_path):
    job = replace(
        _job(tmp_path), width=2, height=2, fps=2, duration_ms=1_000
    )
    failed = _FakeRenderProcess(job.output_path)
    failed.returncode = 1
    failed.stdout = [b"out.mp4: Permission denied\n"]

    def fake_writer(process, active_job, total, *_args):
        process.stdin.write(b"p" * (active_job.width * active_job.height * 4 * total))

    monkeypatch.setattr(renderer, "find_tool", lambda *_args, **_kwargs: "ffmpeg")
    monkeypatch.setattr(renderer, "_write_frames_skia", fake_writer)
    monkeypatch.setattr(
        renderer.subprocess, "Popen", lambda *args, **kwargs: failed
    )

    with pytest.raises(ProcessingError) as excinfo:
        render_subtitle_video(job)

    assert "退出码: 1" in str(excinfo.value)
    assert "占用" in str(excinfo.value)


def test_render_broken_pipe_message_includes_translated_hint(monkeypatch, tmp_path):
    class _BrokenStdin(_FakeRenderStdin):
        def write(self, _payload):
            raise BrokenPipeError("ffmpeg exited while consuming rawvideo")

    job = replace(
        _job(tmp_path), width=2, height=2, fps=2, duration_ms=1_000
    )
    failed = _FakeRenderProcess(job.output_path)
    failed.stdin = _BrokenStdin()
    failed.returncode = 1
    failed.stdout = [b"av_interleaved_write_fd: No space left on device\n"]

    def fake_writer(process, active_job, total, *_args):
        process.stdin.write(b"p" * (active_job.width * active_job.height * 4 * total))

    monkeypatch.setattr(renderer, "find_tool", lambda *_args, **_kwargs: "ffmpeg")
    monkeypatch.setattr(renderer, "_write_frames_skia", fake_writer)
    monkeypatch.setattr(
        renderer.subprocess, "Popen", lambda *args, **kwargs: failed
    )

    with pytest.raises(ProcessingError) as excinfo:
        render_subtitle_video(job)

    assert "管道写入失败" in str(excinfo.value)
    assert "磁盘空间不足" in str(excinfo.value)


def _band_job(tmp_path: Path) -> RenderJob:
    """顶部标题 + 底部歌词 的两块分离场景（中间大片空白 → 适合方案 B）。"""
    background = tmp_path / "bg.mp4"
    background.write_bytes(b"not-real-video")
    style = Style(
        font_size_px=48,
        line_y_position="bottom",
        title_overlays=[TitleOverlay(
            enabled=True,
            text_template="标题",
            anchor="top_center",
            font_size_px=48,
            offset_y=20,
            show_mode="whole",
        )],
    )
    return RenderJob(
        track=_track(),
        style=style,
        background_video_path=background,
        output_path=tmp_path / "out.mp4",
        width=320,
        height=720,
        fps=60,
        duration_ms=1000,
    )


def _img_rows(image: QImage) -> np.ndarray:
    """QImage(RGBA8888) → (height, width*4) uint8 视图（按 bytesPerLine 切齐）。"""
    h = image.height()
    w = image.width()
    bpl = image.bytesPerLine()
    ptr = image.constBits()
    ptr.setsize(image.sizeInBytes())
    arr = np.frombuffer(ptr, dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return arr[:, : w * 4].copy()


# ---------------------------------------------------------------------------
# 条带/多带安全边：动画纵向行程上界（4K 丢字幕修复）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 多进程内存护栏：有界在飞窗口 + 停滞超时
# ---------------------------------------------------------------------------


def test_render_processing_error_cleans_up_ffmpeg_and_output(monkeypatch, tmp_path):
    # 帧生产阶段的 ProcessingError（worker 停滞 / 异常退出）必须走完整清理：
    # 终止 ffmpeg、删除半成品，否则 ffmpeg 会一直等 stdin 并锁住输出文件
    job = replace(_job(tmp_path), width=2, height=2, fps=2, duration_ms=1000)
    fake_process = _FakeRenderProcess(job.output_path)
    job.output_path.write_bytes(b"partial")

    def stall_writer(process, *_args, **_kwargs):
        process.stdin.write(b"partial")
        raise ProcessingError("渲染 worker 超过 60s 无响应")

    monkeypatch.setattr(renderer, "find_tool", lambda _name, _ffmpeg_dir=None: "ffmpeg")
    monkeypatch.setattr(renderer, "_write_frames_skia", stall_writer)
    monkeypatch.setattr(
        renderer.subprocess,
        "Popen",
        lambda *args, **kwargs: fake_process,
    )

    with pytest.raises(ProcessingError, match="无响应"):
        render_subtitle_video(job)

    assert fake_process.terminated is True
    assert not job.output_path.exists()


def test_render_progress_callback_error_cleans_up(monkeypatch, tmp_path):
    # 进度回调抛 RuntimeError（Qt 对象销毁/线程退出竞态）不属于任何既有
    # 清理分支，也必须终止 ffmpeg、删除半成品后原样上抛
    job = replace(_job(tmp_path), width=2, height=2, fps=2, duration_ms=1000)
    fake_process = _FakeRenderProcess(job.output_path)
    job.output_path.write_bytes(b"partial")

    def writer(process, _job, total_frames, _renderer_path, should_cancel, on_progress, _logger=None):
        process.stdin.write(b"partial")
        if on_progress is not None:
            on_progress(1, total_frames)

    def failing_progress(_done, _total):
        raise RuntimeError("Qt 对象已销毁")

    monkeypatch.setattr(renderer, "find_tool", lambda _name, _ffmpeg_dir=None: "ffmpeg")
    monkeypatch.setattr(renderer, "_write_frames_skia", writer)
    monkeypatch.setattr(
        renderer.subprocess,
        "Popen",
        lambda *args, **kwargs: fake_process,
    )

    with pytest.raises(RuntimeError, match="Qt 对象已销毁"):
        render_subtitle_video(job, on_progress=failing_progress)

    assert fake_process.terminated is True
    assert not job.output_path.exists()


# ---------------------------------------------------------------------------
# 输出格式：PNG 序列（透明/含背景）与透明 MOV（QuickTime 动画）
# ---------------------------------------------------------------------------


def _format_job(tmp_path: Path, output_format: str, output_path: Path | None = None):
    job = _job(tmp_path)
    if output_path is None:
        if output_format in {"png_transparent", "png_composited"}:
            output_path = tmp_path / "seq"
        elif output_format == "mov_transparent":
            output_path = tmp_path / "alpha.mov"
        else:
            output_path = job.output_path
    return replace(job, output_format=output_format, output_path=output_path)



@pytest.mark.parametrize("output_format,rgb_composite,expected", [
    ("mp4", False, "yuv420"),  # default: blend in the 4:2:0 the MP4 is encoded in
    ("mp4", True, "auto"),  # opt back into RGB blending
    ("png_composited", False, "auto"),  # RGB output keeps full colour
    ("mov_transparent", False, "auto"),  # alpha formats keep the alpha path
])
def test_build_render_command_overlay_format(tmp_path, output_format, rgb_composite, expected):
    job = replace(_format_job(tmp_path, output_format), rgb_composite=rgb_composite)

    command = build_render_command_contract("ffmpeg", job)
    fg = command[command.index("-filter_complex") + 1]

    overlay_output = "[vraw]" if output_format == "mp4" else "[v]"
    assert f"[bg][ov]overlay=0:0:format={expected}{overlay_output}" in fg
    if output_format == "mp4":
        assert "out_color_matrix=bt709:out_range=tv" in fg
        assert "setparams=range=tv:colorspace=bt709:" in fg
        assert "color_primaries=bt709:color_trc=bt709[v]" in fg
        assert [command[command.index(flag) + 1] for flag in (
            "-color_range", "-colorspace", "-color_primaries", "-color_trc"
        )] == ["tv", "bt709", "bt709", "bt709"]
    # 4:2:0 blending takes planar YUVA from the sidecar; every other path stays RGBA.
    assert command[command.index("-pix_fmt") + 1] == ("yuva420p" if expected == "yuv420" else "rgba")
    assert ("[0:v:0]format=rgba," in fg) == (expected != "yuv420")


@pytest.mark.parametrize("output_format", ["mp4", "png_composited"])
def test_mp4_solid_background_converts_one_frame(tmp_path, output_format):
    job = replace(_format_job(tmp_path, output_format),
                  background_video_path=None, background_source=BackgroundSource(kind="solid", color="#183048"))

    fg = build_render_command_contract("ffmpeg", job)
    fg = fg[fg.index("-filter_complex") + 1]

    held = "trim=end_frame=1,scale=iw:ih:out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709,loop=loop=-1:size=1,setpts=N,"
    # MP4 converts one frame to BT.709 and holds it; the final normalization then passes it through.
    assert (held in fg) == (output_format == "mp4")
    assert ("out_color_matrix" in fg) == (output_format == "mp4")


@pytest.mark.parametrize(("width", "height", "space", "color_range", "expected"), [
    (1920, 1080, "unknown", "unknown", "colorspace=bt709:range=tv"),
    (1280, 720, "unknown", "tv", "colorspace=bt709"),
    (720, 576, "unknown", "unknown", "range=tv"),  # SD keeps FFmpeg's BT.601 default
    (1920, 1080, "bt709", "tv", ""),
    (1920, 1080, "smpte170m", "pc", ""),  # tagged BT.601 / full range is converted
    (1920, 1080, None, None, ""),  # not probed
])
def test_untagged_video_color_params(width, height, space, color_range, expected):
    assert untagged_video_color_params(width, height, space, color_range) == expected


@pytest.mark.parametrize("output_format", ["mp4", "png_composited"])
def test_main_video_color_params_tag_the_source(tmp_path, output_format):
    job = replace(_format_job(tmp_path, output_format), main_background_color_params="colorspace=bt709:range=tv")
    job = replace(job, background_source=BackgroundSource(kind="video", path=str(job.background_video_path)))

    fg = build_render_command_contract("ffmpeg", job)
    fg = fg[fg.index("-filter_complex") + 1]

    assert ("[1:v:0]setparams=colorspace=bt709:range=tv,scale=" in fg) == (output_format == "mp4")


_GAMUT_2020 = "colorspace=all=bt709:iprimaries=bt2020:itrc=bt709:ispace=bt2020nc:irange=tv"


@pytest.mark.parametrize(("args", "expected"), [
    ((1920, 1080, "bt2020nc", "tv", "bt2020", "bt709"), _GAMUT_2020),
    ((3840, 2160, "bt2020nc", "pc", "bt2020", "bt2020-10"),
     "colorspace=all=bt709:iprimaries=bt2020:itrc=bt2020-10:ispace=bt2020nc:irange=pc"),
    ((1920, 1080, "unknown", "unknown", "smpte432", "unknown"),
     "colorspace=all=bt709:iprimaries=smpte432:itrc=bt709:ispace=bt709:irange=tv"),
    ((720, 480, "unknown", "tv", "bt2020", "bt709"),
     "colorspace=all=bt709:iprimaries=bt2020:itrc=bt709:ispace=smpte170m:irange=tv"),
    # Everything below keeps the previous filter graph.
    ((1920, 1080, "bt709", "tv", "bt709", "bt709"), ""),
    ((1920, 1080, "unknown", "unknown", "unknown", "unknown"), ""),
    ((720, 576, "bt470bg", "tv", "bt470bg", "bt470bg"), ""),  # BT.601 primaries unchanged
    ((720, 480, "smpte170m", "tv", "smpte170m", "smpte170m"), ""),
    ((3840, 2160, "bt2020nc", "tv", "bt2020", "smpte2084"), ""),  # HDR10 left alone
    ((3840, 2160, "bt2020nc", "tv", "bt2020", "arib-std-b67"), ""),  # HLG left alone
    ((1920, 1080, "bt2020c", "tv", "bt2020", "bt709"), ""),  # unsupported matrix
    ((1920, 1080, None, None, None, None), ""),  # not probed
])
def test_wide_gamut_conversion_filter(args, expected):
    assert wide_gamut_conversion_filter(*args) == expected


@pytest.mark.parametrize("output_format", ["mp4", "png_composited", "png_transparent", "mov_transparent"])
@pytest.mark.parametrize("gamut", ["", _GAMUT_2020])
def test_main_video_gamut_filter_follows_decode(tmp_path, output_format, gamut):
    job = replace(_format_job(tmp_path, output_format), main_background_gamut_filter=gamut)
    job = replace(job, background_source=BackgroundSource(kind="video", path=str(job.background_video_path)))

    fg = build_render_command_contract("ffmpeg", job)
    fg = fg[fg.index("-filter_complex") + 1]

    has_background = output_format in {"mp4", "png_composited"}
    assert (f"[1:v:0]{gamut},scale=" in fg) == bool(gamut and has_background)
    assert ("colorspace=all" in fg) == bool(gamut and has_background)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 PATH 上的真实 ffmpeg")
def test_wide_gamut_video_background_keeps_its_colours(tmp_path):
    """BT.2020 SDR 背景导出后按 BT.709 显示仍是原色，不再发灰偏色。"""

    import subprocess

    ffmpeg = shutil.which("ffmpeg")
    source = tmp_path / "bt2020.mkv"
    # A BT.709 colour gamut-mapped into BT.2020 and tagged as such, like a BT.2020 SDR download.
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0xE86279:s=320x180:r=60:d=0.2,format=gbrp",
         "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv444p,"
                "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709,"
                "colorspace=all=bt2020:trc=bt709:format=yuv444p10",
         "-c:v", "ffv1", "-color_primaries", "bt2020", "-colorspace", "bt2020nc",
         "-color_trc", "bt709", "-color_range", "tv", str(source)],
        check=True,
    )
    duration = 0.1

    def centre(gamut: str) -> np.ndarray:
        job = replace(
            _job(tmp_path, include_audio=False),
            background_video_path=source,
            background_source=BackgroundSource(kind="video", path=str(source)),
            main_background_gamut_filter=gamut,
        )
        graph = background_scale_chain(job, duration).rstrip(";")
        raw = subprocess.run(
            [ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=16x16:d=1",
             *background_input_args(job.background_source, job, duration),
             "-filter_complex", graph + ";[bg]scale=iw:ih:in_color_matrix=bt709:in_range=tv,format=rgb24[out]",
             "-map", "[out]", "-frames:v", "1", "-f", "rawvideo", "-"],
            capture_output=True, check=True,
        ).stdout
        return np.frombuffer(raw, np.uint8).reshape(180, 320, 3)[90, 160].astype(int)

    expected = np.array([0xE8, 0x62, 0x79])
    assert np.abs(centre(_GAMUT_2020) - expected).max() <= 4
    # Without the conversion the BT.2020 pixels pass as BT.709: the red loses about 35 levels.
    assert np.abs(centre("") - expected).max() > 20


def test_build_render_command_png_transparent_skips_background(tmp_path):
    job = _format_job(tmp_path, "png_transparent")

    command = build_render_command_contract("ffmpeg", job)

    # 透明格式没有背景输入：唯一输入就是字幕层 rawvideo pipe。
    assert command.count("-i") == 1
    fg = command[command.index("-filter_complex") + 1]
    assert "color=c=black@0.0:s=320x180:r=60" in fg
    assert "overlay=0:0:format=auto" in fg
    assert "[1:v:0]" not in fg
    assert command[command.index("-c:v") + 1] == "png"
    pix_fmts = [command[i + 1] for i, part in enumerate(command) if part == "-pix_fmt"]
    assert pix_fmts == ["rgba", "rgba"]  # 输入 pipe 与输出 PNG 都保留 alpha
    assert command[command.index("image2") - 1] == "-f"
    assert command[command.index("-start_number") + 1] == "1"
    pattern = (tmp_path / "seq" / "seq_%06d.png").as_posix()
    assert pattern in command
    # PNG 序列不携带音频，也不该出现 MP4 专属参数。
    assert "1:a:0?" not in command
    assert "-movflags" not in command
    assert "libx264" not in command


def test_build_render_command_png_composited_keeps_background(tmp_path):
    job = _format_job(tmp_path, "png_composited")

    command = build_render_command_contract("ffmpeg", job)

    assert command.count("-i") == 2  # pipe + 背景
    fg = command[command.index("-filter_complex") + 1]
    assert f"[1:v:0]{SQUARE_PIXEL_SCALE},scale=320:180" in fg
    assert command[command.index("-c:v") + 1] == "png"
    pix_fmts = [command[i + 1] for i, part in enumerate(command) if part == "-pix_fmt"]
    assert pix_fmts == ["rgba", "rgb24"]  # 合成画面不透明，输出用 rgb24
    assert "1:a:0?" not in command


def test_build_render_command_mov_transparent_uses_prores4444(tmp_path):
    job = _format_job(tmp_path, "mov_transparent")

    command = build_render_command_contract("ffmpeg", job)

    # 透明 MOV 不解码背景画面，但音频与 MP4 同源（背景视频仅作音频输入）。
    assert command.count("-i") == 2
    assert "1:a:0?" in command
    assert command[command.index("-c:v") + 1] == "prores_ks"
    assert command[command.index("-profile:v") + 1] == "4444"
    # prores_ks 只有 4444/4444 XQ 档支持 alpha，像素格式必须带 A。
    assert command[command.index("-pix_fmt", command.index("-profile:v")) + 1] == (
        "yuva444p10le"
    )
    assert command[command.index("-c:a") + 1] == "pcm_s16le"
    assert str(job.output_path) == command[-1]
    assert "-movflags" not in command
    assert "libx264" not in command


def test_build_render_command_mov_transparent_can_skip_audio(tmp_path):
    job = replace(_format_job(tmp_path, "mov_transparent"), include_audio=False)

    command = build_render_command_contract("ffmpeg", job)

    assert command.count("-i") == 1
    assert "1:a:0?" not in command
    assert "-c:a" not in command


def test_build_render_command_mov_transparent_uses_independent_audio(tmp_path):
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"fake")
    job = replace(
        _format_job(tmp_path, "mov_transparent"),
        background_video_path=None,
        background_source=BackgroundSource(kind="solid", color="#000000"),
        audio_path=audio,
    )

    command = build_render_command_contract("ffmpeg", job)

    assert command[command.index(str(audio)) - 1] == "-i"
    assert "1:a:0?" in command  # 透明格式没有背景输入，独立音频排输入 1


def test_validate_render_job_transparent_requires_audio_source_video(tmp_path):
    missing = tmp_path / "gone.mp4"
    job = replace(
        _format_job(tmp_path, "mov_transparent"),
        background_video_path=missing,
        background_source=BackgroundSource(kind="video", path=str(missing)),
    )

    with pytest.raises(ProcessingError, match="背景素材不存在"):
        validate_render_job(job)


def test_sequence_output_pattern_escapes_literal_percent():
    from krok_helper.subtitle_render.engine.export.export_command import (
        sequence_output_pattern,
    )

    assert (
        sequence_output_pattern(Path("out") / "100%Love")
        == "out/100%%Love/100%%Love_%06d.png"
    )


def test_validate_render_job_rejects_unknown_output_format(tmp_path):
    with pytest.raises(ProcessingError, match="不支持的输出格式"):
        validate_render_job(replace(_job(tmp_path), output_format="avi"))


def test_validate_render_job_allows_missing_background_for_transparent_formats(
    tmp_path,
):
    job = replace(
        _format_job(tmp_path, "mov_transparent"),
        background_video_path=None,
        background_source=None,
    )
    validate_render_job(job)  # 不抛错：透明格式不需要背景


def test_validate_render_job_rejects_non_empty_sequence_folder(tmp_path):
    seq = tmp_path / "seq"
    seq.mkdir()
    (seq / "seq_000001.png").write_bytes(b"old frame")

    with pytest.raises(ProcessingError, match="不是空的"):
        validate_render_job(_format_job(tmp_path, "png_transparent", output_path=seq))


def test_validate_render_job_allows_missing_sequence_folder(tmp_path):
    validate_render_job(_format_job(tmp_path, "png_composited"))


def test_incomplete_sequence_cleanup_removes_pattern_frames_and_folder(tmp_path):
    job = _format_job(tmp_path, "png_transparent")
    seq = job.output_path
    seq.mkdir()
    (seq / "seq_000001.png").write_bytes(b"a")
    (seq / "seq_000002.png").write_bytes(b"b")
    logs: list[str] = []

    renderer._remove_incomplete_output(job, logs.append)

    assert not list(seq.glob("seq_*.png"))
    assert not seq.exists()  # 帧删完后目录已空，顺手移除
    assert any("已清理未完成的 PNG 序列输出" in line for line in logs)


def test_incomplete_sequence_cleanup_keeps_unrelated_files(tmp_path):
    job = _format_job(tmp_path, "png_transparent")
    seq = job.output_path
    seq.mkdir()
    (seq / "seq_000001.png").write_bytes(b"a")
    (seq / "notes.txt").write_bytes(b"keep me")
    logs: list[str] = []

    renderer._remove_incomplete_output(job, logs.append)

    assert (seq / "notes.txt").exists()
    assert seq.is_dir()  # 目录里还有用户文件，保留目录本身


def _patch_render_single(monkeypatch, fake_process, writer=None):
    monkeypatch.setattr(renderer, "find_tool", lambda _name, _ffmpeg_dir=None: "ffmpeg")
    if writer is not None:
        monkeypatch.setattr(renderer, "_write_frames_skia", writer)
    monkeypatch.setattr(
        renderer.subprocess, "Popen", lambda *args, **kwargs: fake_process
    )


class _FakeSequenceProcess(_FakeRenderProcess):
    """ffmpeg 假进程：wait() 时按 fps/时长往序列目录里写帧。"""

    def __init__(self, sequence_dir: Path, frame_count: int, *, write_frames: bool = True):
        super().__init__(sequence_dir)
        self.frame_count = frame_count
        self.write_frames = write_frames

    def wait(self, timeout=None):
        if self.returncode is None:
            if self.write_frames:
                for index in range(1, self.frame_count + 1):
                    name = f"{self.output_path.name}_{index:06d}.png"
                    (self.output_path / name).write_bytes(b"png")
            self.returncode = 0
        return self.returncode


def test_render_png_sequence_success_requires_frames(monkeypatch, tmp_path):
    job = replace(
        _format_job(tmp_path, "png_transparent"), width=2, height=2, fps=2, duration_ms=1000
    )
    fake_process = _FakeSequenceProcess(job.output_path, frame_count=2)
    _patch_render_single(monkeypatch, fake_process)

    result = render_subtitle_video(job)

    assert result == job.output_path
    assert len(list(job.output_path.glob("seq_*.png"))) == 2


def test_render_png_sequence_without_frames_is_failure(monkeypatch, tmp_path):
    job = replace(
        _format_job(tmp_path, "png_transparent"), width=2, height=2, fps=2, duration_ms=1000
    )
    fake_process = _FakeSequenceProcess(job.output_path, frame_count=2, write_frames=False)
    _patch_render_single(monkeypatch, fake_process)

    with pytest.raises(ProcessingError, match="未生成 PNG 序列帧"):
        render_subtitle_video(job)

    assert not job.output_path.exists()  # 空目录也要清掉


def test_render_png_sequence_cancel_cleans_partial_frames(monkeypatch, tmp_path):
    job = replace(
        _format_job(tmp_path, "png_transparent"), width=2, height=2, fps=2, duration_ms=1000
    )

    def writer(process, _job, total_frames, _renderer_path, should_cancel, on_progress, _logger=None):
        process.stdin.write(b"p")
        # 模拟 ffmpeg 已经落了两帧半成品
        for index in (1, 2):
            name = f"{job.output_path.name}_{index:06d}.png"
            (job.output_path / name).write_bytes(b"partial")

    fake_process = _FakeSequenceProcess(job.output_path, frame_count=0)
    _patch_render_single(monkeypatch, fake_process, writer=writer)

    with pytest.raises(ExportCancelled):
        render_subtitle_video(job, should_cancel=lambda: True)

    # 假 ffmpeg 已正常退出（终止标记不适用），但半成品帧与目录必须清掉。
    assert not job.output_path.exists()


def test_render_mov_transparent_success_uses_file_check(monkeypatch, tmp_path):
    job = replace(
        _format_job(tmp_path, "mov_transparent"), width=2, height=2, fps=2, duration_ms=1000
    )
    fake_process = _FakeRenderProcess(job.output_path)
    _patch_render_single(monkeypatch, fake_process)

    result = render_subtitle_video(job)

    assert result == job.output_path
    assert job.output_path.is_file()


def test_build_render_command_mov_qtrle_uses_animation_codec(tmp_path):
    job = _format_job(tmp_path, "mov_qtrle", output_path=tmp_path / "q.mov")

    command = build_render_command_contract("ffmpeg", job)

    # QuickTime 动画档：无损 qtrle + rgba，音频同样取背景视频内嵌轨。
    assert command.count("-i") == 2
    assert "1:a:0?" in command
    assert command[command.index("-c:v") + 1] == "qtrle"
    pix_fmts = [command[i + 1] for i, part in enumerate(command) if part == "-pix_fmt"]
    assert pix_fmts == ["rgba", "rgba"]
    assert command[command.index("-c:a") + 1] == "pcm_s16le"
    assert str(job.output_path) == command[-1]


def test_render_reports_stage_progress_logs(monkeypatch, tmp_path, qapp):
    """准备/收尾各阶段要有状态日志，长导出不能只显示「正在准备…」。"""

    job = replace(
        _format_job(tmp_path, "mov_transparent"),
        width=320,
        height=180,
        duration_ms=1000,
    )
    fake_process = _FakeRenderProcess(job.output_path)
    logs: list[str] = []
    monkeypatch.setattr(renderer, "find_tool", lambda _name, _ffmpeg_dir=None: "ffmpeg")
    monkeypatch.setattr(
        renderer.subprocess, "Popen", lambda *args, **kwargs: fake_process
    )

    render_subtitle_video(job, logger=logs.append)

    assert any("Skia 导出" in str(line) for line in logs)
    assert any("帧已全部提交" in line for line in logs)


def test_preview_tap_composites_gray_base_for_transparent_formats(tmp_path):
    """透明格式的导出监视 jpg 垫中灰底：jpg 无 alpha，黑底看起来像渲染失败。"""

    job = _format_job(tmp_path, "mov_transparent")
    command = build_render_command_contract(
        "ffmpeg", job, preview_image_path=tmp_path / "frame.jpg", preview_width=320
    )

    fg = command[command.index("-filter_complex") + 1]
    assert "color=c=0x3F444C:s=320x180:r=60" in fg
    assert "[vpbg][vpin]overlay=0:0:format=auto[vpcomp]" in fg
    assert "[vpcomp]fps=2,scale=320:-2[vprev]" in fg


def test_preview_tap_keeps_plain_split_for_background_formats(tmp_path):
    job = _job(tmp_path, include_audio=False)
    command = build_render_command_contract(
        "ffmpeg", job, preview_image_path=tmp_path / "frame.jpg"
    )

    fg = command[command.index("-filter_complex") + 1]
    assert "[vpbg]" not in fg
    assert ";[v]split=2[venc][vpin];" in fg


def test_sequence_cleanup_retries_transient_file_locks(tmp_path, monkeypatch):
    """杀软短暂锁定刚写完的帧时，清理要重试而不是留下半成品目录。"""

    job = _format_job(tmp_path, "png_transparent")
    seq = job.output_path
    seq.mkdir()
    (seq / "seq_000001.png").write_bytes(b"a")
    calls = {"n": 0}
    real_unlink = Path.unlink

    def flaky_unlink(self, missing_ok=False):  # noqa: ANN001
        if self.name.endswith(".png") and calls["n"] == 0:
            calls["n"] += 1
            raise PermissionError(13, "file locked by scanner")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    logs: list[str] = []
    try:
        renderer._remove_incomplete_output(job, logs.append)
    finally:
        monkeypatch.undo()

    assert calls["n"] == 1  # 第一次被锁、重试成功
    assert not seq.exists()


def test_title_ir_carries_the_before_state_snapshot_as_one_state() -> None:
    """GPU 侧拿到的标题装饰必须是「单一状态快照」。

    Python 会先把标题的走字前配色/装饰解析进 payload（decoration_kind /
    glow_radius_px / shadow_offset_*），sidecar 直接照单渲染。这条契约一旦
    被改回「按 decoration_before_sync 再分前后态」，关闭同步的旧工程会读回
    全局样式的 decorationKindBefore——标题发光被换成别档、位移取到 0，
    表现为「调大走字前发光，预览毫无变化」。
    """
    from krok_helper.subtitle_render.domain.models import (
        SubtitleStyleScheme,
        TITLE_SCHEME_NAME,
        Style,
        TimingTrack,
        TitleOverlay,
        TitleTimeWindow,
    )
    from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir

    scheme = SubtitleStyleScheme(
        decoration_kind="shadow",
        decoration_kind_before="glow",
        glow_before_radius_px=12,
        glow_after_radius_px=4,
        glow_radius_px=2,
        shadow_before_offset_x=7,
        shadow_before_offset_y=8,
        shadow_offset_x=1,
        shadow_offset_y=2,
    )
    style = replace(
        Style(custom_style_schemes={TITLE_SCHEME_NAME: scheme}),
        decoration_kind="glow",
        decoration_kind_before="shadow",
        decoration_before_sync=False,
    )
    title = TitleOverlay(
        enabled=True,
        text_template="ABC",
        show_mode="custom",
        custom_windows=[TitleTimeWindow(begin_ms=0, end_ms=5_000)],
    )

    payload = title_to_ir(TimingTrack(), style, overlay=title)

    assert payload is not None
    assert payload["decoration_kind"] == "glow"
    assert payload["glow_radius_px"] == 12
    assert payload["shadow_offset_x"] == 7
    assert payload["shadow_offset_y"] == 8


def test_title_ir_carries_layout_space_width_and_biting() -> None:
    """布局域字符排版必须进标题 IR：GPU 侧不能再读全局 Style 的死值。

    回归：布局页把「空格宽度」写入布局后，标题 IR 不带该字段，D2D 以
    ``sourceStyle`` 的全局值为底 → 标题空格宽度对 GPU 完全不生效（CPU
    ``_layout_title_overlay`` 同样只读全局）。角色方案载荷也必须带同一组
    值，否则逐字角色标题会在 D2D 上退回全局。
    """
    from krok_helper.subtitle_render.domain.models import (
        LyricsLayout,
        Style,
        SubtitleStyleScheme,
        TimingTrack,
        TitleOverlay,
        TitleTimeWindow,
    )
    from krok_helper.subtitle_render.engine.render.render_ir import title_to_ir

    layout = LyricsLayout(
        name="标题布局",
        space_width_percent=80,
        allow_biting=True,
        line_alignments=["left"],
    )
    title = TitleOverlay(
        enabled=True,
        text_template="A B",
        show_mode="custom",
        custom_windows=[TitleTimeWindow(begin_ms=0, end_ms=5_000)],
        layout_index=1,
        char_role_labels=[["角色A", None, "角色A"]],
    )
    style = Style(
        space_width_percent=20,
        allow_biting=False,
        layouts=[layout],
        title_overlays=[title],
        custom_style_schemes={"角色A": SubtitleStyleScheme(font_size_px=30)},
    )

    payload = title_to_ir(TimingTrack(), style)

    assert payload is not None
    assert payload["space_width_percent"] == 80
    assert payload["allow_biting"] is True
    for role_payload in payload["role_styles"].values():
        assert role_payload["space_width_percent"] == 80
        assert role_payload["allow_biting"] is True


def test_render_reports_a_skia_failure_without_falling_back_to_the_old_renderer(monkeypatch, tmp_path):
    from krok_helper.subtitle_render.native import skia_backend

    job = replace(_job(tmp_path), width=2, height=2, fps=2, duration_ms=1000)
    processes = []

    def popen(*_args, **_kwargs):
        processes.append(_FakeRenderProcess(job.output_path))
        return processes[-1]

    def reject(*_args, **_kwargs):
        raise skia_backend.SkiaSceneUnsupportedError("Skia 暂不支持当前工程：测试")

    monkeypatch.setattr(renderer, "find_tool", lambda _name, _ffmpeg_dir=None: "ffmpeg")
    monkeypatch.setattr(renderer, "_write_frames_skia", reject)
    monkeypatch.setattr(renderer.subprocess, "Popen", popen)

    with pytest.raises(ProcessingError) as failure:
        render_subtitle_video(job, logger=lambda _line: None)

    assert "Skia 字幕导出失败" in str(failure.value) and "测试" in str(failure.value)
    assert len(processes) == 1
