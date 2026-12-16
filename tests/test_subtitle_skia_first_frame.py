"""Recorded first frames must match a direct draw on the same live GPU target."""
from pathlib import Path
import subprocess
import sys

import pytest

from test_subtitle_skia_preview import (
    FLOATING_WINDOW, REAL_SCENE, desktop_environment, qml_dir,
    assert_vulkan_validation_clean, vulkan_validation_environment,
)


_SETUP_END = "assert panel.current_subtitle_frame() is None"
_CHECK = r'''
from PyQt6.QtCore import QSize, qInstallMessageHandler
from krok_helper.subtitle_render.domain.timing import PostFilterEntry
logs = []
qInstallMessageHandler(lambda kind, context, message: logs.append(message))
quick = panel.canvas._quick_preview
canvas = quick._canvas
receipts = []
canvas.frame_submitted.connect(lambda rev, gen, t: receipts.append((rev, gen, t)))
validate_only = '--validation-only' in sys.argv

def capture():
    if validate_only: return None
    grab = canvas.renderer.grabToImage(QSize(640, 360))
    assert grab is not None
    wait_for(lambda: not grab.image().isNull())
    image = grab.image().convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
    return image.constBits().asstring(image.sizeInBytes())

def direct(revision, time_ms):
    quick.clock._generation += 1
    generation = quick.clock._generation
    assert canvas.request_frame(revision, generation, time_ms)
    wait_for(lambda: (revision, generation, time_ms) in receipts)
    return capture()

for time_ms in (300, 650, 1800):
    transport.set_time(time_ms)
    wait_for(lambda: receipts and receipts[-1][2] == time_ms)
    for index, kind in enumerate(('chromatic', 'wave', 'glitch', 'bloom')):
        look = replace(style, post_filter_enabled=True,
                       post_filters=(PostFilterEntry(kind, strength_pct=50+index, param_pct=35),))
        panel.set_style(look)
        revision = quick._scene._revision
        wait_for(lambda: receipts and receipts[-1][0] == revision)
        assert any(f'revision {revision} ' in line and 'deferred true' in line for line in logs), (kind, logs)
        recorded = capture()
        drawn = direct(revision, time_ms)
        if not validate_only: assert recorded == drawn, (kind, time_ms, effect)

# The clock may change while the new scene is being prepared. Its speculative
# recording must never override the seek generation or present its old time.
look = replace(style, post_filter_enabled=True, post_filters=(PostFilterEntry('wave', strength_pct=80),))
configure = canvas.configure_scene
def configure_then_seek(data, revision):
    accepted = configure(data, revision)
    canvas.configure_scene = configure
    transport.set_time(550)
    return accepted
canvas.configure_scene = configure_then_seek
panel.set_style(look)
revision = quick._scene._revision
wait_for(lambda: receipts and receipts[-1][0] == revision and receipts[-1][2] == 550)
assert any(f'revision {revision} ' in line and 'deferred false' in line for line in logs), logs
recorded, drawn = capture(), direct(revision, 550)
if not validate_only: assert recorded == drawn

# A resize invalidates the speculative target. Replay must reject its old
# dimensions and render directly into the current target without a bad frame.
def configure_then_resize(data, revision):
    accepted = configure(data, revision)
    canvas.configure_scene = configure
    size = canvas.renderer.property('effectiveColorBufferSize')
    canvas.set_subtitle_texture_size(size.width()+64, size.height()+36)
    return accepted
canvas.configure_scene = configure_then_resize
panel.set_style(replace(style, post_filter_enabled=True, post_filters=(PostFilterEntry('bloom', strength_pct=85),)))
revision = quick._scene._revision
wait_for(lambda: receipts and receipts[-1][0] == revision)
assert any(f'revision {revision} ' in line and 'deferred false' in line for line in logs), logs
recorded, drawn = capture(), direct(revision, 550)
if not validate_only: assert recorded == drawn

# Queue a replacement, then tear down without waiting for its preparation. The
# CPU recorder must not retain the item or touch a destroyed GPU owner.
panel.set_style(replace(style, post_filter_enabled=True, post_filters=(PostFilterEntry('bloom'),)))
QTest.qWait(5)
close_preview()
QTest.qWait(100)
print('recorded first frames match direct draws', flush=True)
'''


@pytest.mark.parametrize('effect', [None, 'particle-scanline', 'shadow-motion',
                                   'vertical-zoom-motion', 'particle-image-band', 'linear-color'])
@pytest.mark.parametrize('validation', [False, True], ids=['pixels', 'validation'])
def test_first_frame_recording_preserves_effects_and_latest_seek(qml_dir, tmp_path, effect, validation):
    import os
    if validation and (sys.platform == 'darwin' or not os.environ.get('KROK_VULKAN_VALIDATION')):
        pytest.skip('Needs an active Khronos Vulkan validation layer')
    script = FLOATING_WINDOW[:FLOATING_WINDOW.index(_SETUP_END)+len(_SETUP_END)] + _CHECK
    if effect and effect.startswith('vertical-'):
        from skia_text_fixture import make_font
        make_font(tmp_path / 'vertical.ttf')
    if effect == 'particle-image-band':
        from shutil import copyfile
        copyfile(Path(__file__).with_name('data') / 'guide_anim_3frames.gif', tmp_path / 'scanline.gif')
    binary = qml_dir.parent / ('krok_skia_subtitle_renderer.exe' if sys.platform == 'win32' else 'krok_skia_subtitle_renderer')
    env = desktop_environment() | {
        'KROK_SUBTITLE_SKIA_TARGET': 'gpu',
        'KROK_SUBTITLE_SKIA_DIRECT_PREVIEW': '1', 'KROK_SUBTITLE_GPU_PREVIEW': '1',
        'KROK_SUBTITLE_SKIA_REQUIRE_HARDWARE': '1' if sys.platform == 'win32' else '0',
        'KROK_SUBTITLE_SKIA_RENDERER': str(binary),
        'QT_LOGGING_RULES': 'krok.subtitle.skia.preview.debug=true',
        'QSG_RENDER_LOOP': 'threaded',
    }
    log = tmp_path / 'validation.log'
    if validation: env |= vulkan_validation_environment(log)
    args = [f'--{effect}'] if effect else []
    # Native QQuickView.grabToImage violates swapchain acquire synchronization
    # in Qt 6.11.0 (basic and threaded), reproduced with a bare Rectangle and no
    # Skia. Validate the exact same scene/seek sequence without test readbacks.
    if validation: args.append('--validation-only')
    result = subprocess.run([sys.executable, '-X', 'faulthandler', '-c', script, *args, str(tmp_path)],
        env=env, capture_output=True, text=True, encoding='utf8', errors='replace', timeout=100)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'recorded first frames match direct draws' in result.stdout
    if validation: assert_vulkan_validation_clean(log)


_VIEW_CHECK = r'''
def first_frame():
    if root.property('lastRevision') != 2: return
    timer.stop()
    assert root.property('accepted'), root.property('failure')
    assert root.seek(2, 1, 700)
    QTimer.singleShot(150, lambda: capture(warm))

def warm():
    assert root.warm()
    timer.timeout.disconnect()
    timer.timeout.connect(recorded)
    timer.start(10)

def recorded():
    if root.property('lastRevision') != 3: return
    timer.stop()
    assert root.property('accepted'), root.property('failure')
    assert root.seek(3, 1, 700)
    QTimer.singleShot(150, lambda: capture(direct))

def direct():
    assert root.seek(3, 2, 700)
    QTimer.singleShot(150, lambda: capture(finish))

def finish():
    if not validate_only: assert len(frames) == 3 and frames[0] == frames[1] == frames[2]
    print('recording view verified', flush=True)
    from PyQt6.QtCore import QMetaObject, Qt
    QMetaObject.invokeMethod(view, 'close', Qt.ConnectionType.QueuedConnection)
    QTimer.singleShot(150, app.quit)

frames, grabs = [], []
timer = QTimer()
timer.timeout.connect(first_frame)
timer.start(10)
QTimer.singleShot(15000, app.quit)
sys.exit(app.exec())
'''


@pytest.mark.parametrize('loop', ['basic', 'threaded'])
@pytest.mark.parametrize('validation', [False, True], ids=['pixels', 'validation'])
def test_first_frame_recording_respects_render_owner(qml_dir, tmp_path, loop, validation):
    import os
    if validation and (sys.platform == 'darwin' or not os.environ.get('KROK_VULKAN_VALIDATION')):
        pytest.skip('Needs an active Khronos Vulkan validation layer')
    script = REAL_SCENE[:REAL_SCENE.index('def first_frame():')] + _VIEW_CHECK
    script = script.replace('function rejectScene()',
        'function warm() { return renderer.configureScene(sceneSource.good, 3) }\n    function rejectScene()')
    log = tmp_path / 'validation.log'
    env = desktop_environment() | {'QSG_RENDER_LOOP': loop,
        'QT_LOGGING_RULES': 'krok.subtitle.skia.preview.debug=true', 'QT_FORCE_STDERR_LOGGING': '1'}
    if validation: env |= vulkan_validation_environment(log)
    args = ['validation'] if validation else []
    result = subprocess.run([sys.executable, '-X', 'faulthandler', '-c', script, str(qml_dir), *args],
        env=env, capture_output=True, text=True, encoding='utf8', errors='replace', timeout=40)
    assert result.returncode == 0 and 'recording view verified' in result.stdout, result.stdout+result.stderr
    assert 'deferred true' in result.stderr, result.stderr
    if validation: assert_vulkan_validation_clean(log)
