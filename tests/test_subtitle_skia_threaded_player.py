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
from post_filter_fixture import first_filter


def test_preview_filter_choices_match_saved_style_and_catalog(qapp):
    """不启动渲染线程，逐项核对预览菜单显示的名称、回填索引和实际写入的 ID。"""
    from PyQt6.QtCore import QObject
    from krok_helper.subtitle_render.domain.models import POST_FILTER_LABELS, style_from_dict
    from krok_helper.subtitle_render.frontend.preview.skia_threaded_player import ThreadedPlayerControls

    class Window(QObject):
        def set_style(self, style):
            self.style = style

    window = Window()
    controls = ThreadedPlayerControls(window)
    model = controls.filterModel
    assert model.rowCount() == 1 + len(POST_FILTER_LABELS)
    assert model.data(model.index(0, 0)) == "无滤镜"
    for index, (kind, label) in enumerate(POST_FILTER_LABELS.items(), 1):
        window.style = style_from_dict({"post_filter_enabled": True, "post_filter_kind": kind})
        assert controls.filterIndex == index
        assert model.data(model.index(index, 0)) == label
        # 从关闭状态重新选择同一行，同时覆盖读取与写入两个方向的映射。
        controls.setFilter(0)
        assert controls.filterIndex == 0 and not window.style.post_filter_enabled
        controls.setFilter(index)
        assert window.style.post_filter_enabled and first_filter(window.style).kind == kind


def test_quick_preview_switches_labels_without_changing_quality(qapp):
    from PyQt6.QtCore import QUrl
    from PyQt6.QtQuick import QQuickItem, QQuickView
    from krok_helper import localization
    from krok_helper.localization import apply_language
    from krok_helper.subtitle_render.domain.models import Style
    from krok_helper.subtitle_render.frontend.preview import skia_threaded_player
    from krok_helper.subtitle_render.frontend.preview.transport_bar import TransportBar

    previous = localization._choice or "zh_CN"
    apply_language("zh_CN")
    view = QQuickView()
    view.transport = TransportBar()
    view.style = Style()
    view.transport.set_preview_quality("high")
    controls = skia_threaded_player.ThreadedPlayerControls(view)
    view.rootContext().setContextProperty("playerControls", controls)
    qml_path = Path(skia_threaded_player.__file__).with_name("skia_threaded_player.qml")
    view.setSource(QUrl.fromLocalFile(str(qml_path)))
    try:
        assert view.status() == QQuickView.Status.Ready
        play = view.rootObject().findChild(QQuickItem, "playButton")
        quality = view.rootObject().findChild(QQuickItem, "qualityControl")
        for language, text, label in (("en_US", "Play", "Full (1:1)"),
                                      ("ja_JP", "再生", "高画質（1:1）")):
            apply_language(language)
            controls.retranslate_ui()
            qapp.processEvents()
            assert play.property("text") == text
            assert quality.property("displayText") == label
            assert ("Export is unaffected" if language == "en_US" else "書き出し") in controls.qualityTooltip
            assert quality.property("currentIndex") == 2
            assert view.transport.preview_quality() == "high"
    finally:
        view.setSource(QUrl())
        view.transport.close()
        view.transport.deleteLater()
        view.deleteLater()
        apply_language(previous)



def test_quick_preview_timecode_click_copies_and_menu_offers_formats(qapp, monkeypatch):
    """直画浮窗的时间码是 QML 控件：单击复制显示的时间，右键菜单复制打开那一刻的各格式。"""
    from PyQt6.QtCore import QCoreApplication, QEvent, QObject, QPointF, Qt, QUrl
    from PyQt6.QtGui import QColor, QMouseEvent
    from PyQt6.QtQuick import QQuickItem, QQuickView
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    from krok_helper.localization import apply_language
    from krok_helper import localization
    from krok_helper.subtitle_render.domain.models import Style
    from krok_helper.subtitle_render.frontend.preview import skia_threaded_player
    from krok_helper.subtitle_render.frontend.preview.transport_bar import TransportBar

    previous = localization._choice or "zh_CN"
    apply_language("zh_CN")
    view = QQuickView()
    view.transport = TransportBar()
    view.transport.set_duration(400_000)
    view.style = Style()
    controls = skia_threaded_player.ThreadedPlayerControls(view)
    controls.duration_ms = 400_000
    controls._fps_text = lambda: "FPS 60"
    view.rootContext().setContextProperty("playerControls", controls)
    qml_path = Path(skia_threaded_player.__file__).with_name("skia_threaded_player.qml")
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(qml_path)))
    view.resize(860, 480)
    view.show()

    def click(item, button):
        # 投递事件再由 processEvents 分发：QTest 的同步分发持有 GIL，而悬停提示首次
        # 加载 ToolTip 类型时 QML 加载线程要经 Python 翻译器取 GIL，会互相等死。
        point = QPointF(item.mapToScene(QPointF(item.width() / 2, item.height() / 2)))
        no_button = Qt.MouseButton.NoButton
        for kind, pressed, held in (
            (QEvent.Type.MouseMove, no_button, no_button),
            (QEvent.Type.MouseButtonPress, button, button),
            (QEvent.Type.MouseButtonRelease, button, no_button),
        ):
            global_point = QPointF(view.mapToGlobal(point.toPoint()))
            QCoreApplication.postEvent(view, QMouseEvent(
                kind, point, global_point, pressed, held, Qt.KeyboardModifier.NoModifier))
            qapp.processEvents()

    try:
        assert view.status() == QQuickView.Status.Ready
        QTest.qWaitForWindowExposed(view)
        view.transport.set_time(261_153)
        controls.changed.emit()
        qapp.processEvents()
        root = view.rootObject()
        timecode = root.findChild(QQuickItem, "timecode")
        assert timecode.property("text") == "04:21.15"

        # The overlays must remain legible on white and black without a backplate.
        root.findChild(QQuickItem, "sceneLoader").setVisible(False)
        for background in ("white", "black"):
            root.property("background").setProperty("color", QColor(background))
            frame = view.grabWindow().scaled(view.width(), view.height())
            for name in ("timecode", "playButton", "fpsLabel", "volumeLabel"):
                item = root.findChild(QQuickItem, name)
                origin = item.mapToScene(QPointF()).toPoint()
                area = frame.copy(origin.x(), origin.y(), round(item.width()), round(item.height()))
                levels = [area.pixelColor(x, y).red() for y in range(area.height()) for x in range(area.width())]
                assert min(levels) < 120 and max(levels) > 220, (name, background)
                clear = 255 if background == "white" else 0
                # The two dense Chinese characters occupy more of their tight label.
                clear_fraction = 0.25 if name == "volumeLabel" else 0.5
                assert levels.count(clear) > len(levels) * clear_fraction, (name, background)

        QApplication.clipboard().clear()
        click(timecode, Qt.MouseButton.LeftButton)
        assert QApplication.clipboard().text() == "04:21.15"
        assert timecode.property("text") == "已复制"
        QTest.qWait(30)  # allow Windows to finish serving the first clipboard write

        click(timecode, Qt.MouseButton.RightButton)
        menu = root.findChild(QObject, "timecodeMenu")
        assert menu.property("visible")
        view.transport.set_time(300_000)  # 菜单打开期间播放继续推进
        controls.changed.emit()
        qapp.processEvents()
        lrc = next(item for item in view.contentItem().findChildren(QQuickItem)
                   if item.objectName() == "timecodeCopy_lrc")
        assert lrc.property("text") == "[04:21.15]（LRC）"
        click(lrc, Qt.MouseButton.LeftButton)
        assert QApplication.clipboard().text() == "[04:21.15]"
        assert not menu.property("visible")

        # Reopening must refresh every format without destroying a still-active delegate.
        copies = []

        def record_copy(ms, fmt):
            copies.append((ms, fmt))
            return str(ms)

        monkeypatch.setattr(skia_threaded_player, "copy_timecode", record_copy)
        for fmt in ("display", "milliseconds_clock", "milliseconds", "lrc"):
            click(timecode, Qt.MouseButton.RightButton)
            assert menu.property("visible")
            item = root.findChild(QQuickItem, "timecodeCopy_" + fmt)
            assert item is not None and item.isVisible()
            click(item, Qt.MouseButton.LeftButton)
            assert not menu.property("visible")
            assert copies.pop() == (300_000, fmt)

        def visual_items(parent):
            for child in parent.childItems():
                yield child
                yield from visual_items(child)

        quality = root.findChild(QQuickItem, "qualityControl")
        click(quality, Qt.MouseButton.LeftButton)
        view.grabWindow()  # let the popup's ListView lay out its delegates
        option = next(item for item in visual_items(view.contentItem())
                      if item.objectName() == "qualityOption_0" and item.isVisible())
        click(option, Qt.MouseButton.LeftButton)
        assert view.transport.preview_quality() == "low"
    finally:
        view.hide()
        view.setSource(QUrl())
        view.transport.close()
        view.transport.deleteLater()
        view.deleteLater()
        apply_language(previous)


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
from krok_helper.subtitle_render.domain.models import POST_FILTER_CATEGORY_TABS, POST_FILTER_GROUPS, POST_FILTER_LABELS, Style
from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingLine, TimingChar, RubyAnnotation, PostFilterEntry
def first_kind(style):
    return style.post_filters[0].kind if style.post_filters else ''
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

def click_item(item):
    point=item.mapToScene(QPointF(item.width()/2,item.height()/2))
    QTest.mouseClick(window,Qt.MouseButton.LeftButton,pos=QPoint(round(point.x()),round(point.y())))

def click(name):
    click_item(window.rootObject().findChild(QQuickItem,name))

def popup_items(name):
    """沿视觉树定位可见控件，按从上到下、从左到右的显示顺序排列。"""
    pending=[window.contentItem()]
    found=[]
    while pending:
        item=pending.pop()
        if item.isVisible():
            if item.objectName()==name:
                found.append(item)
            pending.extend(item.childItems())
    return sorted(found,key=lambda item:(item.mapToScene(QPointF()).y(),item.mapToScene(QPointF()).x()))

def choose_category(index, labels):
    """实际点击分类按钮，等菜单换成该组可选项。"""
    tabs=popup_items('filterCategoryTab')
    assert len(tabs)==1+len(POST_FILTER_GROUPS)
    click_item(tabs[index])
    wait(lambda:[item.property('text') for item in popup_items('filterOption')]==labels)
    assert not popup_items('filterGroupHeading')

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
    click('filterControl')
    wait(lambda:len(popup_items('filterGroupHeading')) == len(POST_FILTER_GROUPS))
    headings=popup_items('filterGroupHeading')
    assert [item.property('text') for item in headings] == [
        f'{title} ({len(members)})' for title,members in POST_FILTER_GROUPS]
    click_item(headings[0])
    assert not window.style.post_filter_enabled
    # 从“无滤镜”用方向键跨过两个组标题，回车选择原来的水波效果。
    for _ in range(list(POST_FILTER_LABELS).index('wave')+1):
        QTest.keyClick(window,Qt.Key.Key_Down)
    QTest.keyClick(window,Qt.Key.Key_Return)
    wait(lambda:window.style.post_filter_enabled and first_kind(window.style)=='wave')
    fresh()
    assert before!=capture()
    click('filterControl')
    wait(lambda:len(popup_items('filterCategoryTab'))==1+len(POST_FILTER_GROUPS))
    tabs=popup_items('filterCategoryTab')
    assert [tab.property('text') for tab in tabs]==['全部',*[short for _,short in POST_FILTER_CATEGORY_TABS]]
    for group_index, (_title,members) in enumerate(POST_FILTER_GROUPS,1):
        choose_category(group_index,list(members.values()))
        assert first_kind(window.style)=='wave'
    # 从末组切回全部，分组标题和“无滤镜”重新出现，工程选项仍为水波。
    click_item(popup_items('filterCategoryTab')[0])
    wait(lambda:len(popup_items('filterGroupHeading'))==len(POST_FILTER_GROUPS))
    assert any(item.property('text')=='无滤镜' for item in popup_items('filterOption'))
    choose_category(len(POST_FILTER_GROUPS),list(POST_FILTER_GROUPS[-1][1].values()))
    click_item(popup_items('filterOption')[-1])
    wait(lambda:first_kind(window.style)=='ink_bleed')
    fresh()
    click('filterControl')
    # 重新打开回到“全部”，列表滚到末组的当前滤镜，首个组标题可能已滚出视口。
    wait(lambda:len(popup_items('filterCategoryTab'))==1+len(POST_FILTER_GROUPS)
         and popup_items('filterGroupHeading'))
    # 当前滤镜在另一组，方向键须在屏幕组的前两行之间移动并写回磁带失真的 ID。
    choose_category(3,list(POST_FILTER_GROUPS[2][1].values()))
    QTest.keyClick(window,Qt.Key.Key_Down)
    QTest.keyClick(window,Qt.Key.Key_Return)
    wait(lambda:first_kind(window.style)=='tape_distortion')
    fresh()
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
        window.set_style(replace(style,post_filter_enabled=True,post_filters=(PostFilterEntry('chromatic'),)))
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
