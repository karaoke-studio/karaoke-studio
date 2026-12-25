"""Non-interactive smoke checks executed by packaged build scripts."""

from __future__ import annotations

import multiprocessing as mp


def _square(value: int) -> int:
    return value * value


def run_spawn_smoke() -> int:
    """Exercise a real spawn Pool from the current (possibly frozen) executable."""
    context = mp.get_context("spawn")
    with context.Pool(2) as pool:
        result = pool.map_async(_square, [1, 2, 3, 4]).get(timeout=30)
    return 0 if result == [1, 4, 9, 16] else 1


def run_ai_timing_smoke(python) -> int:
    """Exercise the signed Mac app's external worker without a model or audio file."""
    from strange_uta_game.backend.application.ai_timing import AlignmentRequest, AlignmentToken
    from krok_helper.audio_processing.separation.studio_ai import MacBundleWorker

    request = AlignmentRequest(
        annotation_digest="smoke",
        tokens=[AlignmentToken(index=0, text="a", raw_reading="あ", location=(0, 0, 0), line_idx=0)],
    )
    with MacBundleWorker(python_exe=str(python)) as worker:
        result = worker.run(request, "smoke.wav", {"provider": "fake"}, timeout_s=30)
    return 0 if len(result.spans) == 1 and result.spans[0].end_ms == 1000 else 1


def _subtitle_sample():
    """A one-second line and a plain style in a font every machine has."""
    from PyQt6.QtGui import QFontDatabase

    from krok_helper.subtitle_render.domain.models import (
        Style,
        TimingChar,
        TimingLine,
        TimingTrack,
    )

    family = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont).family()
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar(c, 100 * i) for i, c in enumerate("Skia")], end_ms=1_000)]
    )
    style = Style(
        font_family=family,
        font_family_latin=None,
        font_size_px=48,
        stroke_width_px=0,
        stroke2_width_px=0,
        decoration_kind="none",
        line_y_position="center",
        line_horizontal_layout="center",
        line_lead_in_ms=0,
        entry_anim="none",
        exit_anim="none",
        karaoke_anim="none",
    )
    return track, style


def run_skia_subtitle_smoke() -> int:
    """Render one frame through the bundled Skia sidecar on Skia Raster.

    Build machines may have no GPU, so this checks the packaged sidecar, its
    Qt runtime, ``icudtl.dat`` and the shared-memory frame path on the CPU
    target that every user falls back to.
    """
    from functools import partial
    from pathlib import Path

    from PyQt6.QtWidgets import QApplication

    from krok_helper.subtitle_render.engine.export.native_export import (
        iter_native_rgba_frames_at_times,
    )
    from krok_helper.subtitle_render.engine.text.font_preparation import prepare_fonts
    from krok_helper.subtitle_render.native.skia_backend import (
        SkiaRendererProcess,
        SkiaSelection,
    )
    from krok_helper.subtitle_render.native.skia_process import resolve_skia_renderer_path, skia_qml_import_dir

    app = QApplication.instance() or QApplication([])
    track, style = _subtitle_sample()
    path = resolve_skia_renderer_path()
    # Raster export does not load the QML plugin. Check it separately so a
    # package cannot pass smoke while omitting the native preview module.
    from PyQt6.QtCore import QUrl
    from PyQt6.QtQml import QQmlComponent, QQmlEngine
    from krok_helper.subtitle_render.frontend.preview import skia_quick_canvas

    engine = QQmlEngine()
    engine.addImportPath(str(skia_qml_import_dir(path)))
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        Path(skia_quick_canvas.__file__).with_suffix(".qml"))))
    root = component.create()
    if root is None:
        raise RuntimeError("打包的 Skia 预览模块不可用：\n" + "\n".join(error.toString() for error in component.errors()))
    from PyQt6 import sip
    sip.delete(root)
    sip.delete(engine)
    prepare_fonts(track, style, [])
    factory = partial(SkiaRendererProcess, selection=SkiaSelection("raster", "none", False))
    frames = list(iter_native_rgba_frames_at_times(
        track, style, [500], width=320, height=180, fps=60, duration_ms=1_000,
        renderer_path=path, process_factory=factory,
    ))
    app.processEvents()
    if len(frames) != 1:
        return 2
    _, pixels = frames[0]
    data = bytes(pixels)
    if len(data) != 320 * 180 * 4:
        return 3
    return 0 if any(data[index] for index in range(3, len(data), 4)) else 4


def run_audio_smoke() -> int:
    """Load PortAudio and open its default output device."""
    import sounddevice

    if sounddevice.get_portaudio_version()[0] <= 0:
        return 1
    sounddevice.query_devices(kind="output")
    import numpy as np

    samples = np.zeros((4_800, 2), dtype="float32")
    samples[:, 0] = np.sin(np.arange(4_800, dtype="float32") * (2 * np.pi * 440 / 48_000)) * 0.05
    samples[:, 1] = samples[:, 0]
    with sounddevice.OutputStream(samplerate=48_000, channels=2, dtype="float32") as stream:
        stream.write(samples)
    return 0


def run_multimedia_smoke() -> int:
    """Resolve the bundled Qt plugin, then test the system FFmpeg separately."""
    import ctypes
    import os
    import shutil
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg is required for the packaged multimedia smoke")
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent / "_internal"))
    plugin = bundle_root / "PyQt6/Qt6/plugins/multimedia/libffmpegmediaplugin.so"
    ctypes.CDLL(str(plugin), mode=os.RTLD_NOW)
    with tempfile.TemporaryDirectory(prefix="krok-media-smoke-") as directory:
        media = Path(directory) / "smoke.mp4"
        subprocess.run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i",
            "color=c=black:s=160x90:r=10:d=1", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=1", "-c:v", "libx264", "-pix_fmt",
            "yuv420p", "-c:a", "aac", "-shortest", str(media),
        ], check=True, timeout=30)
        subprocess.run([
            ffmpeg, "-v", "error", "-i", str(media), "-map", "0:v:0", "-map", "0:a:0",
            "-f", "null", "-",
        ], check=True, timeout=30)
        return 0


def run_media_smoke(directory) -> int:
    """Load every audio sample in ``directory`` and export two short videos next to them.

    ``scripts/check_windows_package.py`` prepares the samples and reads ``result.json``. The
    BASS "no sound" device stands in for a sound card, so decoding, the tempo change and the
    playback clock are real while nothing is heard.
    """
    import json
    import os
    import traceback
    from pathlib import Path

    directory = Path(directory)
    result: dict = {"audio": {}, "export": {}}
    try:
        os.environ["STRANGE_UTA_BASS_DEVICE"] = "0"
        for sample in sorted((directory / "audio").iterdir()):
            try:
                result["audio"][sample.name] = _load_and_play(sample)
            except Exception:  # noqa: BLE001 - every format gets its own line in the report
                result["audio"][sample.name] = {"error": traceback.format_exc()}
        result["stretch"] = _stretch_a_tone()
        result["export"] = _export_two_videos(directory)
    except Exception:  # noqa: BLE001 - a windowed program has no console to fail on
        result["error"] = traceback.format_exc()
    (directory / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = "error" in result or any("error" in entry for entry in result["audio"].values())
    return 1 if failed else 0


def _load_and_play(sample) -> dict:
    """Open one file the way the timing editor does and play it at half speed."""
    import time

    import numpy as np
    from strange_uta_game.backend.infrastructure.audio import BassEngine

    if BassEngine is None:
        raise RuntimeError("BASS is not available")
    engine = BassEngine()
    try:
        engine.load(str(sample))
        samples = engine._original_data
        engine.set_speed(0.5)
        engine.play()
        time.sleep(0.5)
        position = engine.get_position_ms()
        return {
            # False: BASS cannot read the format and the editor converted it to WAV first.
            "direct": engine._playback_path == str(sample),
            "duration_ms": engine.get_duration_ms(),
            "peak": 0.0 if samples is None else round(float(np.abs(samples).max()), 3),
            "position_ms_after_half_a_second": position,
        }
    finally:
        engine.release()


def _stretch_a_tone() -> dict:
    """The high-quality slow playback runs through pedalboard."""
    import numpy as np
    from pedalboard import time_stretch

    tone = np.sin(np.arange(44_100, dtype=np.float32) * 0.0627)[None]
    slow = time_stretch(tone, 44_100, stretch_factor=0.5)
    return {"frames": int(slow.shape[1]), "peak": round(float(np.abs(slow).max()), 3)}


def _export_two_videos(directory) -> dict:
    """Export through the product pipeline: GPU requested, then CPU with the Snapdragon encoder.

    A build machine has neither, so these also prove that both fall back instead of failing.
    """
    import sys

    from PyQt6.QtWidgets import QApplication

    from krok_helper.subtitle_render.domain.audio_visualizer import AudioVisualizerConfig
    from krok_helper.subtitle_render.domain.background import BackgroundSource
    from krok_helper.subtitle_render.engine.export.encoder_select import ENCODER_CPU, ENCODER_MEDIAFOUNDATION
    from krok_helper.subtitle_render.engine.export.render_job import RenderJob
    from krok_helper.subtitle_render.engine.renderer import render_subtitle_video
    from krok_helper.subtitle_render.engine.text.font_preparation import prepare_fonts

    app = QApplication.instance() or QApplication([])
    track, style = _subtitle_sample()
    prepare_fonts(track, style, [])
    report = {}
    windows = sys.platform == "win32"
    for name, gpu, encoder in (("gpu", True, ENCODER_CPU),
                               ("cpu", False, ENCODER_MEDIAFOUNDATION if windows else ENCODER_CPU)):
        logs: list[str] = []
        job = RenderJob(
            track, style, directory / "unused", directory / f"{name}.mp4", width=1280, height=720, fps=60,
            background_source=BackgroundSource(kind="solid", color="#183048"),
            audio_path=directory / "audio" / "wav.wav", duration_ms=1_500, encoder_mode=encoder, preset="ultrafast",
            gpu_export_enabled=gpu,
            audio_visualizer=AudioVisualizerConfig(enabled=True, preset="audio_tunnel", variant="hexagon"),
        )
        output = render_subtitle_video(job, logger=lambda message: logs.append(str(message)))
        app.processEvents()
        report[name] = {"bytes": output.stat().st_size, "log": logs}
    return report
