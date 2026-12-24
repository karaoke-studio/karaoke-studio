"""The production detached window must retain its state and threaded owner."""
import pytest

from test_subtitle_skia_preview import qml_dir
from test_subtitle_skia_threaded_player import _run_player


_RUN = r'''
import ctypes, sys, time, faulthandler, os
from dataclasses import replace
from pathlib import Path
faulthandler.dump_traceback_later(25,repeat=True)
os.environ['KROK_SUBTITLE_GPU_PREVIEW']='1'
os.environ.pop('KROK_SUBTITLE_SKIA_DIRECT_PREVIEW',None)
if 'start-cpu' in sys.argv:
    os.environ['KROK_SUBTITLE_GPU_PREVIEW']='0'
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QSize, Qt, QTimer, QThreadPool
from PyQt6.QtQuick import QQuickItem
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget
from krok_helper.subtitle_render.frontend.preview.quick_graphics_api import select_quick_graphics_api
from krok_helper.subtitle_render.frontend.preview.player_window import PreviewPlayerWindow
from krok_helper.subtitle_render.frontend.preview.playback import PlaybackController
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingLine, TimingChar
from krok_helper.subtitle_render.domain.background import BackgroundSource
from krok_helper.subtitle_render.domain.roll import RollSegmentConfig, build_roll_timeline
from krok_helper.subtitle_render.domain.timing import PostFilterEntry
select_quick_graphics_api()
app=QApplication([])
full_workbench='full-workbench' in sys.argv
if full_workbench:
    from krok_helper.subtitle_render.frontend.main_window import SubtitleRenderWindow
    class Settings:
        data={}
        def load(self):return dict(self.data)
        def save(self,data):self.data=dict(data)
    owner=SubtitleRenderWindow(embedded=True,settings_provider=Settings())
    owner.resize(1280,800);owner.show()
    window=owner._preview_window
else:
    owner=QWidget()
    window=PreviewPlayerWindow(owner)
window.resize(800,492)
panel,transport=window.preview_panel,window.transport_bar
graphics=panel.canvas
if full_workbench:
    player=owner._playback
else:
    player=PlaybackController(window)
    transport.attach_playback_controller(player)
    panel.use_external_player(player)
    transport.timeChanged.connect(panel.set_time)
    transport.seekRequested.connect(panel.seek)
    transport.playbackStateChanged.connect(panel.set_playing)
    transport.previewQualityChanged.connect(panel.set_preview_quality)
if 'start-cpu' in sys.argv:
    assert window._threaded_canvas is None and graphics._quick_preview is None
    panel.set_gpu_preview_enabled(True)
surface=window._threaded_canvas
assert surface is not None
quick=graphics._quick_preview
frames,errors=[],[]
surface.frame_submitted.connect(lambda *frame:frames.append(frame))
quick.failed.connect(errors.append)
track=TimingTrack(lines=[TimingLine(chars=[TimingChar('AB',400)],end_ms=1000,
    display_start_override_ms=0,display_end_override_ms=2500)])
style=Style(font_family='Arial' if sys.platform=='win32' else 'DejaVu Sans',font_size_px=120,
    stroke_width_px=3,karaoke_anim='none',entry_anim='fade',exit_anim='fade')
window.set_output_size(640,360)
panel.set_output_size(640,360)
panel.set_background_source(BackgroundSource(kind='solid',color='#204080'))
panel.set_style(style)
panel.set_track(track)
panel.set_duration(3000)
transport.set_duration(3000)
transport.set_time(650)
if full_workbench:
    owner._timing_track=track
    owner._style=style
    owner._nav_btns['preview'].click()
    owner._show_preview_window()
else:
    window.show()

def wait(predicate):
    deadline=time.monotonic()+15
    while not predicate():
        assert not errors,errors
        assert time.monotonic()<deadline,(len(frames),errors)
        QTest.qWait(10)

def fresh():
    revision=quick._scene._revision
    wait(lambda:frames and frames[-1][0]==revision)

def focus_preview():
    # QQuickItem focus alone cannot activate a native window after switching
    # workspaces. Window-scoped shortcuts require an active preview.
    window.raise_()
    window.activateWindow()
    surface.requestActivate()
    surface.rootObject().forceActiveFocus()
    wait(lambda: surface.isActive() and surface.rootObject().hasActiveFocus())

def click(name):
    QTest.qWait(50)
    item=surface.rootObject().findChild(QQuickItem,name)
    point=item.mapToScene(QPointF(item.width()/2,item.height()/2))
    assert 0 <= point.x() < surface.width() and 0 <= point.y() < surface.height(),(name,point,surface.size())
    QTest.mouseClick(surface,Qt.MouseButton.LeftButton,pos=QPoint(round(point.x()),round(point.y())))

fresh()
if full_workbench:
    owner._show_preview_window()
    owner._nav_btns['export'].click();wait(lambda:not window.isVisible())
    owner._nav_btns['preview'].click();wait(window.isVisible)
assert surface.container.isVisible() and not window._top_controls.isVisible()
assert surface.transport is transport and player is graphics._external_player
assert 'PyQt6.QtQuickWidgets' not in sys.modules
assert surface.rootObject().findChild(QQuickItem,'filterControl').isVisible() is False
assert surface.rootObject().findChild(QQuickItem,'timecode').property('text')==transport._timecode.text()
assert surface.rootObject().findChild(QQuickItem,'playButton').property('contentItem') is not None
loader=surface.rootObject().findChild(QQuickItem,'sceneLoader')
viewport=graphics.viewport()
origin=viewport.mapTo(window,QPoint())
assert loader.x()==origin.x() and loader.y()==origin.y()
assert loader.width()==viewport.width() and loader.height()==viewport.height()
def check_controls():
    root=surface.rootObject()
    sizes=(window.size(),surface.size(),surface.contentItem().size().toSize(),root.size().toSize())
    assert all(size==window.size() for size in sizes),sizes
    # Compare the native controls against the retained source widgets.
    window._top_controls.layout().activate()
    transport.layout().activate()
    for name,widget in [('closeButton',window._close_button),('fullscreenButton',window._maximize_button),
                        ('minimizeButton',window._minimize_button),('qualityControl',transport._preview_quality_combo),
                        ('playButton',transport._play_btn),('seekControl',transport._slider),
                        ('timecode',transport._timecode),('volumeControl',transport._volume_slider)]:
        item=root.findChild(QQuickItem,name)
        actual=item.mapToScene(QPointF(item.width()/2,item.height()/2))
        expected=widget.mapTo(window,QPoint(widget.width()//2,widget.height()//2))
        assert abs(actual.x()-expected.x())<=2 and abs(actual.y()-expected.y())<=2,(name,actual,expected)

check_controls()
window.set_media_title(Path('project.yurika'))
assert surface.controls.title=='project.yurika'
transport.set_duration(4500);assert surface.controls.duration==4500
transport.set_preview_quality('low');assert surface.controls.quality==0
assert surface.rootObject().findChild(QQuickItem,'qualityControl').property('currentIndex')==0
surface.controls.setQuality(2);fresh()
click('livePreviewControl')
assert not window.live_preview()
revision=quick._scene._revision
panel.set_style(replace(style,font_size_px=96))
panel.set_track(track)
panel.set_extra_tracks([])
QTest.qWait(200)
pending=surface.rootObject().findChild(QQuickItem,'pendingPreviewControl')
assert quick._scene._revision==revision and pending.isVisible()
click('pendingPreviewControl')
assert quick._scene._revision==revision+1 and not pending.isVisible()
fresh()
panel.set_style(style)
click('refreshPreviewControl');fresh()
assert not graphics.preview_pending and not window.live_preview()
panel.set_style(style)
focus_preview()
QTest.keyClick(surface,Qt.Key.Key_F5)
assert not graphics.preview_pending
fresh()
panel.set_style(style)
surface.controls.setVolume(37);assert transport._volume_slider.value()==37
assert surface.rootObject().findChild(QQuickItem,'volumeControl').property('value')==37
click('playButton');wait(transport.is_playing)
assert not graphics.preview_pending
assert surface.rootObject().findChild(QQuickItem,'playButton').property('text')=='暂停'
click('playButton');wait(lambda:not transport.is_playing())
assert not window.live_preview()
panel.set_style(style)
assert graphics.preview_pending
click('livePreviewControl');fresh()
assert window.live_preview() and not graphics.preview_pending
focus_preview()
QTest.keyClick(surface,Qt.Key.Key_Space);wait(transport.is_playing)
QTest.keyClick(surface,Qt.Key.Key_Space);wait(lambda:not transport.is_playing())
surface.controls.seek(900);assert transport.current_time_ms==900
assert surface.rootObject().findChild(QQuickItem,'seekControl').property('value')==900
click('seekControl')
assert abs(transport.current_time_ms-transport._slider.maximum()/2)<20,(transport.current_time_ms,transport._slider.maximum(),surface.rootObject().property('controlsVisible'))
surface.controls.seek(900)
click('volumeControl');assert abs(transport._volume_slider.value()-50)<=1
surface.controls.setVolume(37)
closed=[];window.userClosed.connect(lambda:closed.append(True))
# Closing destroys the native child. Reopening computes a new workspace size
# before showing it, unlike a page switch which only hides the player.
if not full_workbench:
    owner.resize(1600,900)
workspace_size=window.size()
for previous in (QSize(600,355),QSize(1120,710),None):
    if previous is None:
        click('fullscreenButton');wait(window._is_expanded)
    else:
        window.resize(previous)
    wait(lambda:surface.rootObject().size().toSize()==window.size())
    click('closeButton');wait(lambda:not window.isVisible())
    if full_workbench:
        owner._show_preview_window()
    else:
        window.show_near_workspace()
    wait(surface.isExposed)
    QTest.qWait(50)
    assert window.size()==workspace_size,(window.size(),workspace_size)
    check_controls()
click('closeButton');wait(lambda:not window.isVisible())
assert closed and transport.current_time_ms==900 and not transport.is_playing()
window.show();window.show_controls();wait(surface.container.isVisible)
assert transport.current_time_ms==900
click('minimizeButton');wait(window.is_collapsed)
assert not surface.container.isVisible()
window._restore_from_collapsed();wait(surface.container.isVisible)
fs_btn=surface.rootObject().findChild(QQuickItem,'fullscreenButton')
assert fs_btn.property('iconSource').fileName()=='window-maximize.svg'
window.resize(800,492);QTest.qWait(50)
before_max=window.geometry()
click('fullscreenButton');wait(window._is_expanded)
wait(lambda:fs_btn.property('iconSource').fileName()=='window-restore.svg')
window.hide();QTest.qWait(50);window.show();window.show_controls();wait(surface.container.isVisible)
click('fullscreenButton');wait(lambda:not window._is_expanded())
wait(lambda:fs_btn.property('iconSource').fileName()=='window-maximize.svg')
assert window.geometry().size()==before_max.size()
click('fullscreenButton');wait(window._is_expanded)
window.hide();QTest.qWait(50);window.show();window.show_controls();wait(surface.container.isVisible)
click('minimizeButton');wait(window.is_collapsed)
QTest.qWait(100)
assert window.size()==QSize(220,44) and not window._is_expanded()
window._restore_from_collapsed();wait(surface.container.isVisible)
window.resize(800,492)

# Resizing must keep the project's own shape. A 16:9 canvas would crop the
# top and bottom of every other shape, hiding titles placed near the edge.
def check_canvas(step):
    wait(lambda:surface.rootObject().size().toSize()==window.size())
    QTest.qWait(50)
    origin=viewport.mapTo(window,QPoint())
    actual=(loader.x(),loader.y(),loader.width(),loader.height())
    assert actual==(origin.x(),origin.y(),viewport.width(),viewport.height()),(step,window.size(),actual)

for output in ((1080,720),(720,1280),(640,360)):
    window.set_output_size(*output);panel.set_output_size(*output)
    check_canvas((output,'output'))
    for size in (QSize(1000,700),QSize(700,500)):
        window.resize(size);check_canvas((output,'resize'))
    click('fullscreenButton');wait(window._is_expanded);check_canvas((output,'fullscreen'))
    click('fullscreenButton');wait(lambda:not window._is_expanded());check_canvas((output,'restored'))
window.resize(800,492);fresh()

# Pre/post roll retains the established compositor and its shared media sink.
plan=build_roll_timeline(RollSegmentConfig(enabled=True,duration_ms=1000),
    RollSegmentConfig(enabled=True,duration_ms=1000),main_media_end_ms=3000,track_end_ms=3000)
panel.set_roll_plan(plan)
wait(lambda:not surface.container.isVisible())
assert not graphics.uses_skia_quick_preview and window._top_controls.isVisible()
panel.set_roll_plan(None)
wait(surface.container.isVisible);fresh()
# Explicit CPU selection and return use the same controls and clock.
panel.set_gpu_preview_enabled(False)
wait(lambda:not surface.container.isVisible())
panel.set_gpu_preview_enabled(True)
wait(surface.container.isVisible);fresh()
for index in range(5):
    window.hide();QTest.qWait(20);window.show();window.show_controls()
    panel.set_style(replace(style,post_filter_enabled=True,post_filters=(PostFilterEntry(('wave','bloom')[index%2]),)))
    fresh()
assert transport._volume_slider.value()==37
import tempfile
with tempfile.TemporaryDirectory() as folder:
    source=Path(folder)/'video.mp4';source.touch()
    assert surface.controls.acceptsDrop(source.as_uri())
    dropped=[];panel.pathDropped.connect(dropped.append)
    surface.controls.drop(source.as_uri());assert dropped==[source]
assert not surface.controls.acceptsDrop('https://example.com/video.mp4')

library=ctypes.CDLL(sys.argv[2])
create=library.krokCreatePreviewTestRenderDelay
create.argtypes=[ctypes.c_void_p,ctypes.c_int];create.restype=ctypes.c_void_p
active=library.krokPreviewTestRenderDelayActive
active.argtypes=[ctypes.c_void_p];active.restype=ctypes.c_bool
token=create(sip.unwrapinstance(surface),120);assert token
during=[]
pulse=QTimer();pulse.setInterval(5);pulse.setTimerType(Qt.TimerType.PreciseTimer)
pulse.timeout.connect(lambda:during.append(time.perf_counter()) if active(token) else None)
pulse.start()
observed=len(frames);started=time.perf_counter()
quick.clock.seek(750)
deadline=QTimer();deadline.setSingleShot(True);deadline.timeout.connect(app.quit);deadline.start(15000)
def check():
    if len(frames)<=observed or time.perf_counter()-started<.35:return
    pulse.stop();checker.stop()
    print('ISOLATION',len(during),flush=True)
    player.shutdown()
    quick.deactivate()
    graphics._stop_async_renderer()
    if full_workbench:owner.shutdown_for_host_exit()
    window.close()
    app.quit()
checker=QTimer();checker.setInterval(5);checker.timeout.connect(check);checker.start()
app.exec()
assert len(frames)>observed and not errors,(frames,errors)
QThreadPool.globalInstance().waitForDone(10000)
window.deleteLater();owner.deleteLater()
QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
'''


@pytest.mark.parametrize('validation',[False,True],ids=['controls-lifecycle','validation'])
def test_workbench_native_surface_reuses_transport_and_render_thread(qml_dir,tmp_path,validation):
    _run_player(qml_dir,tmp_path,'threaded',validation,code=_RUN)


def test_workbench_page_navigation_and_host_shutdown(qml_dir,tmp_path):
    _run_player(qml_dir,tmp_path,'threaded',True,extra=('full-workbench',),code=_RUN)


def test_workbench_creates_native_surface_only_after_enabling_skia_gpu(qml_dir,tmp_path):
    _run_player(qml_dir,tmp_path,'threaded',False,extra=('start-cpu',),code=_RUN)
