"""Native-window preview: real controls, owner threads and GUI responsiveness."""
from pathlib import Path
import os
import re
import subprocess
import sys

import pytest

from test_subtitle_skia_preview import (
    qml_dir, desktop_environment, assert_vulkan_validation_clean, vulkan_validation_environment,
)


_RUN = r'''
import ctypes, json, sys, time, faulthandler
faulthandler.dump_traceback_later(25,repeat=True)
from pathlib import Path
from dataclasses import replace
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QMetaObject, QPoint, QPointF, QSize, Qt, QTimer, QThreadPool
from PyQt6.QtQuick import QQuickItem
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget
from krok_helper.subtitle_render.frontend.preview.quick_graphics_api import select_quick_graphics_api
from krok_helper.subtitle_render.frontend.preview.skia_threaded_player import SkiaThreadedPlayer
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingLine, TimingChar, RubyAnnotation
from krok_helper.subtitle_render.domain.background import BackgroundSource
select_quick_graphics_api()
app=QApplication([])
owner=QWidget()
window=SkiaThreadedPlayer(owner)
window.resize(800,450)
frames,errors=[],[]
window.frame_submitted.connect(lambda *frame:frames.append(frame))
window.failed.connect(errors.append)
track=TimingTrack(lines=[TimingLine(chars=[TimingChar('A',400),TimingChar('B',700)],end_ms=1000,
    display_start_override_ms=0,display_end_override_ms=2500)],
    rubies=[RubyAnnotation('AB','ab',pos_start_ms=400,pos_end_ms=1000)])
style=Style(font_family='Arial' if sys.platform=='win32' else 'DejaVu Sans', font_size_px=120,
    stroke_width_px=3,decoration_kind='glow',glow_radius_px=5,karaoke_anim='none',entry_anim='fade',exit_anim='fade')
window.set_background_source(BackgroundSource(kind='solid',color='#204080'))
window.set_source(track,style,width=640,height=360,duration_ms=3000)
window.transport.set_time(650)
if 'video' in sys.argv:
    media=Path(sys.argv[sys.argv.index('video')+1])
    window.set_background_source(BackgroundSource(kind='video',path=str(media)))
    window.transport.set_audio_source(media)
window.show()

def wait(predicate):
    deadline=time.monotonic()+15
    while not predicate():
        assert not errors,errors
        assert time.monotonic()<deadline,(frames,errors)
        QTest.qWait(10)

def fresh():
    revision=window.scene._revision
    wait(lambda:frames and frames[-1][0]==revision)

def click(name):
    item=window.rootObject().findChild(QQuickItem,name)
    point=item.mapToScene(QPointF(item.width()/2,item.height()/2))
    QTest.mouseClick(window,Qt.MouseButton.LeftButton,pos=QPoint(round(point.x()),round(point.y())))

def capture():
    grab=window.renderer.grabToImage(QSize(640,360))
    wait(lambda:not grab.image().isNull())
    image=grab.image()
    return image.constBits().asstring(image.sizeInBytes())

fresh()
print('initial frame',flush=True)
validate='validation' in sys.argv
if 'video' in sys.argv:
    print('video play',flush=True)
    window.transport.play()
    sink=window.video_output.property('videoSink')
    wait(lambda:sink.videoFrame().isValid())
    print('video pause',flush=True)
    window.transport.pause()
    print('video paused',flush=True)
    if not validate:
        # A decoded frame can reach QVideoSink before its Quick texture is
        # presented. Check an actual video-local point, including window DPR.
        deadline=time.monotonic()+5
        while True:
            grab=window.rootObject().grabToImage(QSize(800,450))
            wait(lambda:not grab.image().isNull())
            image=grab.image()
            point=window.video_output.mapToScene(QPointF(20,30))
            pixel=image.pixelColor(round(point.x()*image.width()/window.width()),
                                   round(point.y()*image.height()/window.height()))
            if pixel.red()>120 and pixel.blue()<100:break
            assert time.monotonic()<deadline,pixel.name()
            QTest.qWait(30)
if not validate:
    before=capture()
    window.controls.setFilter(2)
    fresh()
    assert before!=capture()
    # The controls are inside the same Quick scene, above the video/subtitles.
    click('playButton');wait(window.transport.is_playing)
    QTest.qWait(100)
    click('playButton');wait(lambda:not window.transport.is_playing())
    window.controls.seek(900);wait(lambda:frames[-1][2]==900)
    window.controls.setVolume(37);assert window.controls.volume==37
    window.controls.setQuality(0);fresh()
    assert window.renderer.property('effectiveColorBufferSize').width()==160
    window.controls.setQuality(2);fresh()
    window.controls.fullscreen();wait(lambda:window.visibility()==window.Visibility.FullScreen)
    window.controls.fullscreen();wait(lambda:window.visibility()==window.Visibility.Windowed)
    fresh()
    for _ in range(2):
        QMetaObject.invokeMethod(window,'hide',Qt.ConnectionType.QueuedConnection)
        wait(lambda:not window.isVisible())
        QMetaObject.invokeMethod(window,'show',Qt.ConnectionType.QueuedConnection)
        wait(window.isVisible)
        window.transport.set_time(650)
        window.set_style(replace(style,post_filter_enabled=True,post_filter_kind='chromatic'))
        fresh()

library=ctypes.CDLL(sys.argv[2])
create=library.krokCreatePreviewTestRenderDelay
create.argtypes=[ctypes.c_void_p,ctypes.c_int];create.restype=ctypes.c_void_p
active=library.krokPreviewTestRenderDelayActive
active.argtypes=[ctypes.c_void_p];active.restype=ctypes.c_bool
token=create(sip.unwrapinstance(window),120)
print('native delay created',flush=True)
assert token
during=[]
pulse=QTimer();pulse.setInterval(5);pulse.setTimerType(Qt.TimerType.PreciseTimer)
pulse.timeout.connect(lambda:during.append(time.perf_counter()) if active(token) else None)
pulse.start()
observed=len(frames)
observation_start=time.perf_counter()
window.clock.seek(750)
deadline=QTimer();deadline.setSingleShot(True);deadline.timeout.connect(app.quit);deadline.start(15000)
def check():
    # Skia's receipt is queued before Qt finishes its entire frame. Keep the
    # timer alive through the later beforeRendering test callback as well.
    if len(frames)<=observed or time.perf_counter()-observation_start<0.35:return
    pulse.stop();checker.stop()
    print('ISOLATION',len(during),flush=True)
    print('THREAD_WINDOW_VERIFIED',flush=True)
    window.request_close()
checker=QTimer();checker.setInterval(5);checker.timeout.connect(check);checker.start()
app.exec()
print('event loop stopped',flush=True)
assert len(frames)>observed and not errors,(frames,errors)
window.shutdown()
print('shutdown returned',flush=True)
QThreadPool.globalInstance().waitForDone(10000)
window.deleteLater();owner.deleteLater()
QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
'''


@pytest.mark.parametrize('loop', ['threaded', 'basic'])
@pytest.mark.parametrize('validation', [False, True], ids=['pixels-controls', 'validation'])
def test_threaded_player_controls_and_gui_during_native_render(qml_dir, tmp_path, loop, validation):
    _run_player(qml_dir,tmp_path,loop,validation)


def _run_player(qml_dir,tmp_path,loop,validation,extra=(),code=_RUN):
    if validation and (sys.platform=='darwin' or not os.environ.get('KROK_VULKAN_VALIDATION')):
        pytest.skip('Needs an active Khronos Vulkan validation layer')
    binary=qml_dir.parent/('krok_skia_subtitle_renderer.exe' if sys.platform=='win32' else 'krok_skia_subtitle_renderer')
    helper=qml_dir.parent/('subtitle_skia_preview_test_control.dll' if sys.platform=='win32' else
        'libsubtitle_skia_preview_test_control.dylib' if sys.platform=='darwin' else 'libsubtitle_skia_preview_test_control.so')
    env=desktop_environment() | {'QSG_RENDER_LOOP':loop,'KROK_SUBTITLE_SKIA_RENDERER':str(binary),
        'KROK_SUBTITLE_SKIA_REQUIRE_HARDWARE':'1' if sys.platform=='win32' else '0',
        'QT_FORCE_STDERR_LOGGING':'1','QT_LOGGING_RULES':'krok.subtitle.skia.preview.debug=true'}
    log=tmp_path/'validation.log'
    if validation:env|=vulkan_validation_environment(log)
    stdout_path,stderr_path=tmp_path/'player.stdout.log',tmp_path/'player.stderr.log'
    with stdout_path.open('wb') as stdout_file,stderr_path.open('wb') as stderr_file:
        try:
            result=subprocess.run([sys.executable,'-X','faulthandler','-c',code,str(qml_dir),str(helper),
                *(['validation'] if validation else []),*extra],env=env,stdout=stdout_file,stderr=stderr_file,timeout=70)
        except subprocess.TimeoutExpired:
            pytest.fail('Preview timeout:\n'+stdout_path.read_text(encoding='utf8',errors='replace')+'\n'+
                stderr_path.read_text(encoding='utf8',errors='replace')[-6500:])
    result.stdout=stdout_path.read_text(encoding='utf8',errors='replace')
    result.stderr=stderr_path.read_text(encoding='utf8',errors='replace')
    assert result.returncode==0,result.stdout+result.stderr
    match=re.search(r'ISOLATION (\d+)',result.stdout)
    assert match,result.stdout+result.stderr
    assert (int(match[1])>=3) if loop=='threaded' else (int(match[1])==0),result.stdout+result.stderr
    assert f'gui={str(loop=="basic").lower()}' in result.stderr,result.stderr
    if validation:assert_vulkan_validation_clean(log)


@pytest.mark.parametrize('validation',[False,True],ids=['pixels','validation'])
def test_threaded_player_video_and_controls_share_one_scene(qml_dir,tmp_path,validation):
    import shutil
    ffmpeg=shutil.which('ffmpeg')
    if ffmpeg is None:
        ffmpeg=pytest.importorskip('imageio_ffmpeg').get_ffmpeg_exe()
    video=tmp_path/'video.mp4'
    subprocess.run([ffmpeg,'-hide_banner','-loglevel','error','-y',
        '-f','lavfi','-i','color=c=0xb04020:s=320x180:r=30:d=2',
        '-f','lavfi','-i','sine=frequency=440:sample_rate=44100:duration=2',
        '-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac','-shortest',str(video)],check=True)
    _run_player(qml_dir,tmp_path,'threaded',validation,('video',str(video)))
