"""Skia export through the product pipe and real FFmpeg decoders."""

from dataclasses import replace
import subprocess
import wave

import numpy as np
import pytest
from PyQt6.QtGui import QColor, QFontDatabase, QImage

from krok_helper.errors import ProcessingError
from krok_helper.subtitle_render.domain.background import BackgroundMotion, BackgroundSource, ImagePlacement
from krok_helper.subtitle_render.domain.frame_rate import frame_timestamp
from krok_helper.subtitle_render.domain.models import TitleTimeWindow
from krok_helper.subtitle_render.domain.paint import KaraokeColorState, KaraokeColors, PaintFill
from krok_helper.subtitle_render.domain.roll import RollSegmentConfig
from krok_helper.subtitle_render.engine.export.render_job import (
    OUTPUT_FORMAT_MOV_QTRLE, OUTPUT_FORMAT_MOV_TRANSPARENT, OUTPUT_FORMAT_PNG_COMPOSITED,
    OUTPUT_FORMAT_PNG_TRANSPARENT, RenderJob, is_png_sequence,
)
from krok_helper.subtitle_render.engine.renderer import render_subtitle_video
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess
from test_subtitle_skia_protocol import application, binary, collect, export_ffmpeg, selection, solid_title, supported_project

# Thumbnail/export tests drive the real Skia sidecar (default tests swap in a null renderer).
pytestmark = pytest.mark.real_skia


WIDTH, HEIGHT = 320, 180
AUDIO_RATE = 48000


@pytest.fixture(params=['gpu', 'raster'])
def export_target(request, monkeypatch):
    monkeypatch.setenv('KROK_SUBTITLE_SKIA_TARGET', request.param)
    monkeypatch.setenv('KROK_SUBTITLE_SKIA_FALLBACK', 'none')
    return request.param


def write_tone(path, frequency, duration_ms):
    clock = np.arange(AUDIO_RATE * duration_ms // 1000)
    samples = (np.sin(2 * np.pi * frequency * clock / AUDIO_RATE) * 6000).astype('<i2')
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((1, 2, AUDIO_RATE, len(samples), 'NONE', 'not compressed'))
        audio.writeframes(samples.tobytes())
    return samples


def decode(ffmpeg, path, *args):
    result = subprocess.run([ffmpeg, '-v', 'error', '-i', str(path), *args, '-'], capture_output=True, timeout=40)
    assert result.returncode == 0, result.stderr.decode(errors='replace')
    return result.stdout


def decode_frames(ffmpeg, path):
    data = decode(ffmpeg, path, '-map', '0:v:0', '-threads', '1', '-f', 'rawvideo', '-pix_fmt', 'rgba')
    return np.frombuffer(data, np.uint8).reshape(-1, HEIGHT, WIDTH, 4)


def decode_audio(ffmpeg, path):
    data = decode(ffmpeg, path, '-map', '0:a:0', '-f', 's16le', '-ac', '1', '-ar', str(AUDIO_RATE))
    return np.frombuffer(data, '<i2')


def read_png(path):
    image = QImage(str(path)).convertToFormat(QImage.Format.Format_RGBA8888)
    assert (image.width(), image.height()) == (WIDTH, HEIGHT)
    pointer = image.constBits()
    pointer.setsize(image.sizeInBytes())
    return np.frombuffer(bytes(pointer), np.uint8).reshape(HEIGHT, WIDTH, 4)


def export(job, ffmpeg, target):
    log, progress = [], []
    result = render_subtitle_video(job, ffmpeg_dir=ffmpeg.parent, logger=log.append,
                                   on_progress=lambda done, total: progress.append((done, total)))
    executor = 'GPU' if target == 'gpu' else 'Raster CPU'
    assert any(f'Skia 字幕后端：{executor}' in entry for entry in log), log
    assert progress == [(frame, len(progress)) for frame in range(1, len(progress) + 1)]
    return result, len(progress)


def test_export_keeps_each_title_in_a_long_medley(binary, supported_project, export_target, tmp_path):
    track, style = supported_project
    # Title windows include their end time. Give each 20 fps frame exactly one title.
    titles = [
        replace(solid_title(style), text_template='T', font_size_px=32, offset_x=10 + 14 * i, offset_y=5,
                fill=PaintFill(color='#0000FF'), custom_windows=[TitleTimeWindow(i * 50, i * 50 + 49, 0, 0)])
        for i in range(20)
    ]
    style = replace(style, title_overlays=titles, custom_style_schemes={})
    job = RenderJob(track, style, tmp_path / 'unused', tmp_path / 'medley', width=WIDTH, height=HEIGHT,
                    fps=20, duration_ms=1000, output_format=OUTPUT_FORMAT_PNG_TRANSPARENT, include_audio=False,
                    gpu_export_enabled=export_target == 'gpu')
    result, count = export(job, export_ffmpeg(tmp_path), export_target)
    assert count == len(titles)
    for path, title in zip(sorted(result.glob('*.png')), titles, strict=True):
        frame = read_png(path)
        _, x = np.where((frame[..., 2] > 200) & (frame[..., 0] < 50) & (frame[..., 3] > 200))
        assert x.size and title.offset_x <= x.min() < title.offset_x + 10


def test_default_mp4_preserves_sung_and_unsung_colours(binary, supported_project, export_target, tmp_path):
    track, style = supported_project
    style = replace(style, font_size_px=72, font_weight=900, karaoke_colors=KaraokeColors(
        before=KaraokeColorState(text=PaintFill(color='#80F0141E')),
        after=KaraokeColorState(text=PaintFill(color='#E06E0A')),
    ))
    job = RenderJob(track, style, tmp_path / 'unused', tmp_path / 'colour.mp4',
                    width=640, height=360, fps=60, duration_ms=1000, export_start_ms=550,
                    export_end_ms=566, include_audio=False, gpu_export_enabled=export_target == 'gpu',
                    background_source=BackgroundSource(kind='solid', color='#000000'))
    ffmpeg = export_ffmpeg(tmp_path)
    result, count = export(job, ffmpeg, export_target)
    assert count == 1
    decoded = decode(ffmpeg, result, '-f', 'rawvideo', '-pix_fmt', 'rgb24')
    actual = np.frombuffer(decoded, np.uint8).reshape(360, 640, 3)
    with SkiaRendererProcess(binary, selection=selection(export_target)) as process:
        process.configure(track, style, width=640, height=360, fps=60, duration_ms=1000)
        (rgba,), _ = collect(process, [550])

    # Compare flat glyph interiors over black, clear of 4:2:0 chroma bleed.
    for colour, alpha in [((240, 20, 30), 128), ((224, 110, 10), 255)]:
        mask = (rgba[..., 3] == alpha) & (np.abs(rgba[..., :3].astype(int) - colour).max(axis=2) <= 2)
        interior = np.lib.stride_tricks.sliding_window_view(mask, (5, 5)).all(axis=(-1, -2))
        assert interior.sum() > 10
        expected = np.array(colour) * alpha / 255
        measured = np.median(actual[2:-2, 2:-2][interior], axis=0)
        assert np.max(np.abs(measured - expected)) <= 5, (measured, expected)


@pytest.fixture
def textured_export_project(supported_project, tmp_path):
    from skia_text_fixture import make_font
    font_id = QFontDatabase.addApplicationFont(str(make_font(tmp_path / 'material.ttf', family='Material Export')))
    assert font_id >= 0
    track, style = supported_project
    track = replace(track, lines=[replace(line, chars=[replace(char, text='A') for char in line.chars])
                                  for line in track.lines])
    try:
        yield track, replace(style, font_family='Material Export', font_family_latin=None)
    finally:
        QFontDatabase.removeApplicationFont(font_id)


@pytest.mark.parametrize('kind,layer', [
    ('crumpled_foil', 'text'), ('satin', 'text'), ('flowing_ice', 'text'), ('lava_embers', 'text'),
    ('water_surface', 'text'), ('flowing_ice', 'shadow'),
])
def test_textured_material_png_export_matches_native(binary, textured_export_project, export_target, tmp_path, kind, layer):
    track, style = textured_export_project
    before = PaintFill(mode='material', color='#80D7A639', material_kind=kind)
    after = replace(before, color='#805A9BC7')
    palette = style.karaoke_colors or KaraokeColors()
    colors = replace(palette, before=replace(palette.before, **{layer: before}), after=replace(palette.after, **{layer: after}))
    style = replace(style, karaoke_colors=colors, karaoke_anim='none', entry_anim='none', exit_anim='none')
    if layer == 'shadow':
        style = replace(style, decoration_kind='shadow', decoration_before_sync=True, shadow_offset_x=12, shadow_offset_y=9)
    output = tmp_path / kind
    job = RenderJob(track, style, tmp_path / 'unused', output, width=WIDTH, height=HEIGHT,
                    fps=60, duration_ms=1000, output_format=OUTPUT_FORMAT_PNG_TRANSPARENT, include_audio=False,
                    gpu_export_enabled=export_target == 'gpu')
    result, count = export(job, export_ffmpeg(tmp_path), export_target)
    assert count == 60
    paths = sorted(result.glob('*.png'))
    indices = [12, 33, 55]
    with SkiaRendererProcess(binary, selection=selection(export_target)) as process:
        process.configure(track, style, width=WIDTH, height=HEIGHT, fps=60, duration_ms=1000)
        reference, _ = collect(process, [frame_timestamp(i, 60) for i in indices])
    for index, expected in zip(indices, reference, strict=True):
        actual = read_png(paths[index])
        assert (expected[..., 3] > 0).any()
        assert np.abs(actual.astype(int) - expected.astype(int)).max() <= 1


def test_clip_matches_complete_skia_frame_interval(binary, supported_project, export_target, tmp_path):
    track, style = supported_project
    from krok_helper.subtitle_render.engine.text.font_preparation import prepare_fonts
    prepare_fonts(track, style, [])
    job = RenderJob(
        track, style, tmp_path / 'unused', tmp_path / 'full',
        background_source=BackgroundSource(kind='solid', color='#183048'),
        width=WIDTH, height=HEIGHT, fps=60, duration_ms=1000,
        output_format=OUTPUT_FORMAT_PNG_COMPOSITED, include_audio=False,
        gpu_export_enabled=export_target == 'gpu',
    )
    ffmpeg = export_ffmpeg(tmp_path)
    full, full_count = export(job, ffmpeg, export_target)
    clip, clip_count = export(replace(job, output_path=tmp_path / 'clip',
                                     export_start_ms=217, export_end_ms=717), ffmpeg, export_target)
    assert full_count == 60 and clip_count == 30
    complete = sorted(full.glob('*.png'))
    selected = sorted(clip.glob('*.png'))
    for source, frame in zip(complete[13:43], selected):
        assert np.array_equal(read_png(source), read_png(frame))


def test_clip_dialog_uses_selected_skia_preview_and_releases_workers(binary, supported_project, export_target, tmp_path):
    import time
    from PyQt6.QtWidgets import QApplication
    from krok_helper.subtitle_render.frontend.dialogs.export_clip import ExportClipDialog

    track, style = supported_project
    job = RenderJob(track, style, tmp_path / 'unused', tmp_path / 'clip.mp4',
                    width=WIDTH, height=HEIGHT, fps=60, duration_ms=1000,
                    background_source=BackgroundSource(kind='solid'))
    dialog = ExportClipDialog(job, position_ms=500, gpu_preview=export_target == 'gpu')
    try:
        dialog.show()
        deadline = time.monotonic() + 15
        while dialog.preview.current_subtitle_frame() is None and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(.01)
        assert dialog.preview.current_subtitle_frame() is not None
        assert dialog.preview.canvas._async_renderer.selection.target == export_target
        assert dialog.preview.canvas._async_renderer.current_backend_mode == ('gpu' if export_target == 'gpu' else 'cpu')
    finally:
        dialog.reject()
        assert dialog.preview.canvas._async_renderer is None
        dialog.deleteLater()
        QApplication.processEvents()


def test_export_page_always_uses_skia_and_gpu_switches_pick_the_target(binary, supported_project, monkeypatch, tmp_path):
    import time
    from PyQt6.QtWidgets import QApplication
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
    from krok_helper.subtitle_render.frontend.preview.skia_async import SkiaAsyncSubtitleRenderer

    saved_choices: list[object] = []

    class Settings:
        def load(self):
            return {}

        def save(self, state):
            if 'use_skia_backend' in state.get('output', {}):
                saved_choices.append(state['output']['use_skia_backend'])

    monkeypatch.setenv('KROK_SUBTITLE_SKIA_FALLBACK', 'none')
    window = SubtitleRenderWindow(embedded=True, settings_provider=Settings())
    try:
        controls = window._export_controls
        assert not hasattr(controls, 'skia_backend_check')
        track, style = supported_project
        window._timing_track = track
        window._style = style
        controls.gpu_preview_check.setChecked(True)
        controls.gpu_export_check.setChecked(True)
        panel = window._preview_panel
        assert isinstance(panel.canvas._async_renderer, SkiaAsyncSubtitleRenderer)
        panel.set_output_size(WIDTH, HEIGHT)
        panel.set_style(style)
        panel.set_track(track)
        panel.set_time(550)
        window._preview_window.show()
        deadline = time.monotonic() + 20
        while panel.current_subtitle_frame() is None and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(.01)
        assert panel.current_subtitle_frame() is not None
        assert panel.canvas._async_renderer.current_backend_mode == 'gpu'

        controls.format_combo.setCurrentIndex(controls.format_combo.findData(OUTPUT_FORMAT_PNG_TRANSPARENT))
        controls.directory_edit.setText(str(tmp_path))
        controls.name_edit.setText('ui-skia')
        job = window._build_render_job()
        assert not hasattr(job, 'use_skia_backend') and job.gpu_export_enabled
        controls.gpu_preview_check.setChecked(False)
        assert panel.canvas._async_renderer.selection.target == 'raster'
        controls.gpu_export_check.setChecked(False)
        raster_job = window._build_render_job()
        assert not raster_job.gpu_export_enabled
        window._save_persisted_state()
        assert saved_choices == []
        job = replace(job, width=WIDTH, height=HEIGHT, fps=30, duration_ms=1000)
        result, count = export(job, export_ffmpeg(tmp_path), 'gpu')
        assert count == 30 and any(read_png(path)[..., 3].any() for path in result.glob('*.png'))
    finally:
        window._preview_window.close()
        window.close()
        window.deleteLater()
        QApplication.processEvents()


@pytest.mark.parametrize('fmt', [OUTPUT_FORMAT_PNG_TRANSPARENT, OUTPUT_FORMAT_PNG_COMPOSITED,
                                 OUTPUT_FORMAT_MOV_QTRLE, OUTPUT_FORMAT_MOV_TRANSPARENT])
def test_export_format_samples(binary, supported_project, export_target, fmt, tmp_path):
    ffmpeg = export_ffmpeg(tmp_path)
    track, style = supported_project
    colors = KaraokeColors(before=KaraokeColorState(text=PaintFill(color='#9CE6732A'), stroke=PaintFill(color='#B026348A')),
                          after=KaraokeColorState(text=PaintFill(color='#C050D19B'), stroke=PaintFill(color='#9019577D')))
    style = replace(style, stroke_width_px=3, karaoke_colors=colors)
    sequence = is_png_sequence(fmt)
    output = tmp_path / ('字幕の連番' if sequence else '字幕の映像.mov')
    tone_path = tmp_path / '歌声の音軌.wav'
    tone = write_tone(tone_path, 625, 1000)
    job = RenderJob(track, style, tmp_path / 'unused', output, fps=120, duration_ms=1000,
                    width=WIDTH, height=HEIGHT, gpu_export_enabled=export_target == 'gpu',
                    output_format=fmt, audio_path=tone_path,
                    background_source=BackgroundSource(kind='solid', color='#183048'))
    result, count = export(job, ffmpeg, export_target)
    assert result == output and count == 120
    indices = [32, 71, 109]
    times = [frame_timestamp(index, job.fps) for index in indices]
    with SkiaRendererProcess(binary, selection=selection(export_target)) as process:
        process.configure(track, style, width=WIDTH, height=HEIGHT, fps=job.fps, duration_ms=job.duration_ms)
        reference, _ = collect(process, times)
    if sequence:
        paths = sorted(result.iterdir())
        assert [path.name for path in paths] == [f'{output.name}_{i:06d}.png' for i in range(1, 121)]
        actual = np.array([read_png(paths[index]) for index in indices])
        before = paths[0].read_bytes()
        with pytest.raises(ProcessingError, match='文件夹已存在'):
            render_subtitle_video(job, ffmpeg_dir=ffmpeg.parent, on_process_started=lambda _: pytest.fail('started FFmpeg'))
        assert sorted(result.iterdir()) == paths and paths[0].read_bytes() == before
    else:
        frames = decode_frames(ffmpeg, result)
        assert len(frames) == 120
        actual = frames[indices]
        np.testing.assert_array_equal(decode_audio(ffmpeg, result), tone)

    reference = np.asarray(reference, dtype=np.int16)
    difference = np.abs(actual.astype(np.int16) - reference)
    alpha = reference[..., 3]
    assert (alpha == 0).any() and ((alpha > 32) & (alpha < 224)).sum() > 100
    assert np.any(reference[0] != reference[-1])
    if fmt == OUTPUT_FORMAT_PNG_COMPOSITED:
        background = np.array([24, 48, 72])
        assert (actual[..., 3] == 255).all()
        assert np.abs(actual[:, 0, 0, :3] - background).max() <= 2
        opacity = alpha[..., None] / 255
        expected = reference[..., :3] * opacity + background * (1 - opacity)
        assert np.abs(actual[..., :3] - expected)[alpha >= 16].mean() <= 2
    else:
        prores = fmt == OUTPUT_FORMAT_MOV_TRANSPARENT
        assert difference[..., 3].max() <= (1 if prores else 0)
        assert difference[..., :3][alpha >= 16].mean() <= (8 if prores else 1)


@pytest.mark.parametrize('fit', ['contain', 'cover'])
def test_export_mp4_rolls_keep_picture_and_audio_timeline(binary, supported_project, export_target, tmp_path, fit):
    ffmpeg = export_ffmpeg(tmp_path)
    track, style = supported_project
    track = replace(track, lines=[replace(line, display_start_override_ms=0, display_end_override_ms=1000)
                                  for line in track.lines])
    image_path = tmp_path / '背景の画像.png'
    image = QImage(160, 120, QImage.Format.Format_RGB32)
    image.fill(QColor('#17D72F'))
    assert image.save(str(image_path))
    main_audio = tmp_path / '本編.wav'
    write_tone(main_audio, 625, 1200)

    def roll(color, name, frequency):
        path = tmp_path / name
        write_tone(path, frequency, 200)
        return RollSegmentConfig(enabled=True, source=BackgroundSource(kind='solid', color=color),
                                 duration_ms=200, main_transition_ms=0, self_transition_ms=0, audio_path=str(path))

    output = tmp_path / '動画の書き出し.mp4'
    job = RenderJob(track, style, tmp_path / 'unused', output, width=WIDTH, height=HEIGHT,
                    background_source=BackgroundSource(kind='image', path=str(image_path), image_fit=fit),
                    audio_path=main_audio, main_audio_end_ms=1200, fps=60, preset='ultrafast',
                    gpu_export_enabled=export_target == 'gpu', pre_roll=roll('#D12331', '前奏.wav', 390),
                    post_roll=roll('#2331D1', '後奏.wav', 885))
    result, count = export(job, ffmpeg, export_target)
    frames = decode_frames(ffmpeg, result)
    assert len(frames) == count == 96
    for index, expected in [(6, [209, 35, 49]), (39, [23, 215, 47]), (90, [35, 49, 209])]:
        assert np.abs(frames[index, 10, WIDTH // 2, :3] - expected).max() <= 4
    expected_edge = [0, 0, 0] if fit == 'contain' else [23, 215, 47]
    assert np.abs(frames[39, 10, 3, :3] - expected_edge).max() <= 4
    assert (frames[39, ..., :3].min(axis=-1) > 160).sum() > 100
    assert (frames[[6, 90], ..., :3].min(axis=-1) > 160).sum() == 0

    samples = decode_audio(ffmpeg, result)
    assert abs(len(samples) - int(AUDIO_RATE * 1.6)) <= 1024  # AAC packet padding.
    for center_ms, frequency in [(100, 390), (650, 625), (1500, 885)]:
        center = AUDIO_RATE * center_ms // 1000
        radius = AUDIO_RATE // 20
        window = samples[center - radius:center + radius]
        spectrum = np.abs(np.fft.rfft(window * np.hanning(len(window))))
        assert np.sqrt(np.mean(window.astype(float) ** 2)) > 1500
        assert abs(np.argmax(spectrum) * AUDIO_RATE / len(window) - frequency) <= 10


@pytest.mark.parametrize("variant", ["plain", "filtered", "animated"])
def test_mp4_image_and_motion_match_preview_between_rolls(binary, supported_project, export_target, tmp_path, qtbot, variant):
    from krok_helper.subtitle_render.engine.visualizer.scene import with_background_motion
    from krok_helper.subtitle_render.frontend.properties.layout_preview import BackgroundStill

    ffmpeg = export_ffmpeg(tmp_path)
    track, style = supported_project
    track = replace(track, lines=[replace(line, display_start_override_ms=500, display_end_override_ms=1200)
                                  for line in track.lines])
    image = QImage(480, 360, QImage.Format.Format_RGBA8888)
    image.fill(QColor('#80B42878'))
    placement = ImagePlacement(65, 50, 27, -17, '#123456')
    if variant != "plain":
        from PyQt6.QtGui import QPainter
        painter = QPainter(image)
        painter.fillRect(240, 0, 240, 360, QColor('#12c08f'))
        painter.end()
        placement = replace(placement, rotation_deg=-27, blur_px=6, frost_pct=70,
                            brightness_pct=10, contrast_pct=85, saturation_pct=160,
                            vignette_pct=85, overlay_pct=32, overlay_color="#a74861",
                            gradient_pct=95, gradient_color="#03bceb", gradient_direction="right")
    if variant == "animated":
        placement = replace(placement, bloom_pct=60, grain_pct=29, light_leak_pct=60,
                            breath_pct=3, drift_pct=3, light_flow_pct=80)
    source = BackgroundSource(kind='image', path=str(tmp_path / 'picture.png'), image_fit='contain',
                              image_placement=placement,
                              motion=BackgroundMotion('rain', scenery='cosmos'),
                              media_motion=BackgroundMotion('sakura', 180, 125))
    assert image.save(source.path)

    def roll(color):
        return RollSegmentConfig(enabled=True, source=BackgroundSource(kind='solid', color=color),
                                 duration_ms=200, main_transition_ms=0, self_transition_ms=0, auto_offset_subtitles=False)

    job = RenderJob(track, style, None, tmp_path / 'motion.mp4', width=WIDTH, height=HEIGHT,
                    background_source=source, fps=60, main_audio_end_ms=1200, include_audio=False,
                    gpu_export_enabled=export_target == 'gpu', pre_roll=roll('#D12331'), post_roll=roll('#2331D1'))
    if variant != "plain":
        # Keep H.264 from quantizing the fine grain or bleeding it into the first post-roll frame.
        job = replace(job, crf=0)
    result, count = export(job, ffmpeg, export_target)
    frames = decode_frames(ffmpeg, result)
    assert len(frames) == count == 96
    for segment, color in [(frames[:12], [209, 35, 49]), (frames[84:], [35, 49, 209])]:
        assert np.abs(segment[..., :3] - color).max() <= 5

    # Render the same Skia overlay at the preview playhead and composite it over the Qt image.
    scene = with_background_motion(None, source, start_ms=200, end_ms=1400)
    with SkiaRendererProcess(binary, selection=selection(export_target)) as process:
        process.configure(track, style, width=WIDTH, height=HEIGHT, fps=60, duration_ms=1600, audio_visualizer=scene)
        rgba, _ = collect(process, [frame_timestamp(i, 60) for i in range(12, 84)])
    preview = BackgroundStill(None)
    preview.set_source(source, ffmpeg.parent)
    for index, (actual, overlay) in enumerate(zip(frames[12:84], rgba, strict=True)):
        if placement.animated and index not in (0, 23, 53, 71):
            continue
        if index == 0 or placement.animated:
            ms = frame_timestamp(index, 60)
            qtbot.waitUntil(lambda: preview.at(ms, (WIDTH, HEIGHT)) is not None, timeout=10000)
            _, background, _ = preview.at(ms, (WIDTH, HEIGHT))
            background = background.convertToFormat(QImage.Format.Format_RGB888)
            rgb = np.frombuffer(background.constBits().asstring(background.sizeInBytes()), np.uint8).reshape(HEIGHT, WIDTH, 3)
        alpha = overlay[..., 3:4] / 255
        reference = overlay[..., :3] * alpha + rgb * (1 - alpha)
        error = np.abs(actual[..., :3] - reference)
        # H.264 4:2:0 subsamples chroma. Compare full-resolution luma on tiny moving petals.
        petals = alpha[:HEIGHT // 3, :, 0] > 0.5
        luma = (actual[..., :3] - reference) @ [0.2126, 0.7152, 0.0722]
        assert petals.any() and np.abs(luma[:HEIGHT // 3][petals]).mean() < 12
        assert error.mean() < 5
    preview.stop()


def test_parallel_export_workers_match_one_worker_byte_for_byte(binary, supported_project, export_target, monkeypatch):
    from krok_helper.subtitle_render.engine.export import native_export
    from krok_helper.subtitle_render.engine.export.native_export import iter_native_rgba_frames_at_times
    from krok_helper.subtitle_render.engine.text.font_preparation import prepare_fonts
    track, style = supported_project
    prepare_fonts(track, style, [])
    times = [frame_timestamp(index, 60) for index in range(84)]
    # 其他程序占满内存或显存时导出会减少线程；这里要的是三个线程都开起来。
    monkeypatch.setattr(native_export, 'available_memory_bytes', lambda: None)
    monkeypatch.setattr(native_export, 'video_memory_reader', lambda *_args: None)

    def frames(threads):
        logs = []
        factory = lambda *args, **kwargs: SkiaRendererProcess(*args, selection=selection(export_target), **kwargs)
        out = [bytes(frame) for _, frame in iter_native_rgba_frames_at_times(
            track, style, times, width=WIDTH, height=HEIGHT, fps=60, threads=threads, chunk_frames=11,
            process_factory=factory, verify_frame_identity=True, reuse_range_mapping=True, borrow_rgba=True,
            on_log=logs.append)]
        assert logs == [f'Skia 导出并行渲染：固定 {threads} 个工作线程',
                        'Skia 导出共享内存：每帧 0.22 MiB（rgba8888），首批 11 帧']
        return out

    single = frames(1)
    assert sum(any(frame[3::4]) for frame in single) > 30
    # Workers own their scene copies and devices; frames are identical and in order.
    assert frames(3) == single
