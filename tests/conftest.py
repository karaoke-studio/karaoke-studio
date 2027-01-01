"""测试套件级 Qt 应用生命周期管理。

各测试文件惯用 ``QApplication.instance() or QApplication([])`` 自建应用，且引用
只活在 fixture / 测试局部。模块跑完引用被 GC 时，PyQt6 会随 C++ QApplication 的
销毁**连带删除所有 QObject**——包括 qfluentwidgets 的全局 ``qconfig`` 单例。之后
同进程里任何再创建 qfluentwidgets 控件的测试都会撞上::

    RuntimeError: wrapped C/C++ object of type QConfig has been deleted

（此前表现为多个测试文件合跑时互相污染、单跑各自全过。）

这里在任何测试运行前创建一个进程级 QApplication，并用模块全局钉住引用；后续
所有 ``QApplication.instance() or ...`` 都命中它，谁也不会把它送去 GC。
"""

from __future__ import annotations

import functools
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# pytest 会把本目录放入 sys.path。直接导入同目录模块，避免命中 SUG 的 tests 包。
from qt_offscreen import isolate_macos_window_effects

# 先把 Qt/qfluentwidgets 的导入链预热好，再让 pytest 去导入测试模块。
# 直接在 pytest 的导入环境里首次加载 PyQt6.QtSvg 会报
# ``DLL load failed: 找不到指定的程序``（同一个解释器 ``python -c`` 正常），
# 预热后普通 ``python -m pytest`` 与 xdist worker 都不再需要额外的启动脚本。
try:
    import krok_helper.audio_processing.separation.ai_timing_host  # noqa: F401
except Exception:  # pragma: no cover - 预热失败不应连带测试收集失败
    pass

import pytest

_PINNED_QAPP = None

# Windows 自带字体。同一族的粗体、斜体要一起给，否则按字重取字形的用例会落到别的族。
_OFFSCREEN_FONT_FILES = (
    "arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf",
    "times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf",
    "segoeuil.ttf", "segoeuisl.ttf", "segoeui.ttf", "seguisb.ttf", "segoeuib.ttf", "seguibl.ttf",
    "seguili.ttf", "seguisli.ttf", "segoeuii.ttf", "seguisbi.ttf", "segoeuiz.ttf", "seguibli.ttf",
    "YuGothR.ttc", "YuGothM.ttc", "YuGothB.ttc", "meiryo.ttc", "meiryob.ttc",
    "msgothic.ttc", "msyh.ttc", "msyhbd.ttc", "malgun.ttf", "malgunbd.ttf", "seguisym.ttf", "seguiemj.ttf",
)


def _load_offscreen_fonts() -> None:
    """Qt 的 offscreen 平台在 Windows 上一款字体都没有，文字宽度和字体解析全部失真。

    已经有字体（真实平台，或用 ``QT_QPA_FONTDIR`` 指定了目录）时什么都不做。
    """
    from PyQt6.QtGui import QFontDatabase

    if os.name != "nt" or QFontDatabase.families():
        return
    folder = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Fonts")
    for name in _OFFSCREEN_FONT_FILES:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            QFontDatabase.addApplicationFont(path)


@pytest.fixture(scope="session", autouse=True)
def _pinned_qapp():
    global _PINNED_QAPP
    from PyQt6.QtWidgets import QApplication

    _PINNED_QAPP = QApplication.instance() or QApplication([])
    _load_offscreen_fonts()
    with pytest.MonkeyPatch.context() as patch:
        isolate_macos_window_effects(_PINNED_QAPP, patch)
        yield _PINNED_QAPP


# 这些模块专门测设置文件的路径解析 / 原子写，会自行用 APPDATA 等做隔离；
# 强制 KARAOKE_STUDIO_SETTINGS_DIR 会盖掉它们要验证的解析逻辑。
_SETTINGS_PATH_AWARE_MODULES = frozenset({"test_settings_atomic_io"})


def _stop_media_outputs(widgets) -> None:
    """销毁窗口前显式停掉测试懒创建的 QMediaPlayer。

    与 ``test_subtitle_render_transport._release_media_objects`` 同一套防御：
    若把 QMediaPlayer/QAudioOutput 留给解释器退出时的 Python GC 与 PyQt6
    多媒体后端 C++ 析构竞争，会段错误（Python 3.14 退出期尤甚）。
    """
    try:
        from PyQt6.QtCore import QUrl
        from PyQt6.QtMultimedia import QMediaPlayer
    except ImportError:
        return
    for widget in widgets:
        for attr in ("_player", "_video_player"):
            player = getattr(widget, attr, None)
            if isinstance(player, QMediaPlayer):
                try:
                    player.stop()
                    player.setSource(QUrl())
                    player.setAudioOutput(None)
                    player.setVideoOutput(None)
                except (RuntimeError, TypeError):
                    pass


@pytest.fixture(autouse=True)
def _strict_skia_scene_rejection(request, monkeypatch):
    """产品默认省略 Skia 不支持的元素；大量旧用例断言的是严格拒绝，测试里默认关闭。

    省略机制自身的用例（test_subtitle_skia_omission）保持产品默认值。
    """
    if request.module.__name__.endswith("test_subtitle_skia_omission"):
        yield
        return
    from krok_helper.subtitle_render.engine.render import skia_omission

    monkeypatch.setattr(skia_omission, "OMIT_UNSUPPORTED_BY_DEFAULT", False)
    yield


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_skia: 预览与属性缩略图使用真实 Skia sidecar（默认换成空渲染器）",
    )


class _NullFontPreparation:
    """空渲染器不读字体资源：字体准备立即完成。"""

    def prepare(self, *args, **kwargs):
        return iter(())

    def clear(self) -> None:
        pass


@functools.cache
def _null_skia_renderer_class():
    from PyQt6.QtCore import QObject, pyqtSignal
    from PyQt6.QtGui import QImage

    from krok_helper.subtitle_render.native.skia_backend import SkiaSelection

    class NullSkiaRenderer(QObject):
        """与 ``SkiaAsyncSubtitleRenderer`` 同接口但不起 sidecar、不出帧。"""

        frame_ready = pyqtSignal(QImage, int)
        renderProgress = pyqtSignal(int, str)
        backendModeChanged = pyqtSignal(str)
        omitted = pyqtSignal(str)
        renderError = pyqtSignal(object)
        supports_font_preparation_steps = True

        def __init__(self, width, height, parent=None, *, gpu_enabled=True):
            super().__init__(parent)
            self.selection = SkiaSelection.from_environment(gpu_enabled=gpu_enabled)
            self.font_preparation_cache = _NullFontPreparation()
            self.current_backend_mode = None
            self.backend_label = "Skia"
            self.target = (int(width), int(height), 1.0)
            self.state = None
            self.requests: list[int] = []
            self.playing = False
            self.stopped = False

        def set_state(self, track, style, extra_tracks=None, **kwargs):
            self.state = (track, style, extra_tracks, kwargs)

        def set_render_target(self, width, height, device_pixel_ratio=1.0):
            self.target = (int(width), int(height), float(device_pixel_ratio))

        def set_size(self, width, height):
            self.set_render_target(width, height, self.target[2])

        def set_playing(self, playing):
            self.playing = bool(playing)

        def request(self, t_ms):
            self.requests.append(int(t_ms))

        def stop(self):
            self.stopped = True

    return NullSkiaRenderer


@pytest.fixture(autouse=True)
def _null_skia_preview(request, monkeypatch):
    """默认不起 Skia sidecar：预览换成空渲染器，属性缩略图不渲染。

    需要真实 Skia 的用例标 ``@pytest.mark.real_skia``，或请求真 sidecar 的 ``binary``
    fixture（它在未提供 sidecar 时自行跳过）；不读本机是否编过 sidecar，
    用例自行判断 ``skia_sidecar_available()`` 并跳过。
    """
    if request.node.get_closest_marker("real_skia") is not None or "binary" in request.fixturenames:
        yield
        return
    from krok_helper.subtitle_render.frontend.preview import preview_graphics
    from krok_helper.subtitle_render.frontend.properties.controls import (
        skia_thumbnail_service,
    )

    monkeypatch.setattr(
        preview_graphics, "SkiaAsyncSubtitleRenderer", _null_skia_renderer_class()
    )
    monkeypatch.setattr(
        skia_thumbnail_service.SkiaThumbnailService, "enabled", staticmethod(lambda: False)
    )
    yield


@pytest.fixture
def skia_clips(monkeypatch):
    """属性缩略图只由 Skia 绘制：返回 ``clip(canvas)``，取该画布最近向 Skia 请求的片段键。

    默认用例不起 sidecar，画布不出画面；比较片段键即可核对样片随所选效果、样式而变，
    画面本身由 ``test_subtitle_skia_thumbnails`` 等真 sidecar 用例覆盖。
    """
    from krok_helper.subtitle_render.frontend.properties.controls.skia_thumbnail_service import (
        SkiaThumbnailSlot,
    )

    requested = {}
    show = SkiaThumbnailSlot.show

    def record(slot, key, build_clip):
        requested[id(slot._widget)] = key
        return show(slot, key, build_clip)

    monkeypatch.setattr(SkiaThumbnailSlot, "show", record)
    return lambda canvas: requested.get(id(canvas))


@pytest.fixture(autouse=True)
def _reap_stray_toplevel_widgets():
    """测试结束后立刻回收本测试新建的无父顶层窗口。

    背景：大量 GUI 测试构造 ``SubtitleRenderWindow`` / 面板后不再销毁，
    全进程的泄漏窗口会累积到 ``test_subtitle_render_property_panel`` 等
    模块级 ``qapp`` teardown 一次性 ``topLevelWidgets()`` 批量关闭——
    ``topLevelWidgets()`` 是进程级的，那一个 teardown 实测最多 308s
    （占全量 18m38s 的 27%），且随累积量超线性、量级不稳定（12s~308s），
    还让进程堆持续膨胀，拖慢其它依赖 ``gc.collect()`` 的测试。

    这里按测试粒度回收：进入测试前快照顶层窗口集合，结束后只处理新增项。
    pytest 按 scope 排序实例化 fixture：更高作用域（session/module/class）
    的 fixture 先于本函数级 autouse fixture 实例化，它们的窗口天然落在
    快照里不会被误回收；函数级 fixture 的 teardown 按逆序先于本 fixture
    收尾，也不会撞上已删的 C++ 对象。各模块末尾的批量关闭保留作兜底，
    泄漏变少后它本身不再产生可观耗时。
    """
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        yield
        return
    before = {id(widget) for widget in QApplication.topLevelWidgets()}
    yield
    strays = [
        widget
        for widget in QApplication.topLevelWidgets()
        if id(widget) not in before
    ]
    if not strays:
        return
    _stop_media_outputs(strays)
    for widget in strays:
        try:
            widget.close()
            widget.deleteLater()
        except RuntimeError:
            # C++ 对象已随其它路径销毁（fixture 自行 deleteLater 等）。
            continue
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.fixture(autouse=True)
def _reset_project_folder():
    """作品文件夹是进程级单例：每个测试从「未设置」开始，结束后丢弃。"""
    from krok_helper.project_folder import reset_project_folder_for_tests

    reset_project_folder_for_tests()
    yield
    reset_project_folder_for_tests()


@pytest.fixture(autouse=True)
def _no_nvenc_trial_encodes(monkeypatch):
    """Windows and exports must not run trial encodes with the machine's real FFmpeg."""
    from krok_helper.subtitle_render.engine.export import encoder_probe

    monkeypatch.setattr(encoder_probe, "PROBES_ENABLED", False)
    # Nor see this machine's GPUs: hints would depend on where the tests run.
    monkeypatch.setattr(encoder_probe, "present_gpus", lambda: ())
    monkeypatch.setattr(encoder_probe, "known_present_gpus", lambda: None)
    encoder_probe.clear_memory_cache()
    yield
    encoder_probe.clear_memory_cache()


@pytest.fixture(autouse=True)
def _isolated_app_settings(request, tmp_path_factory, monkeypatch):
    """给每个测试一份独立的设置目录。

    ``SubtitleRenderWindow`` 等窗口在构造和交互时会读写真实的
    ``%APPDATA%\\Karaoke Studio\\settings.json``：跑一次测试就把用例里的导出
    参数（CRF / 编码器 / 画布尺寸 / 输出目录…）写进用户的真实配置；反过来用户
    的配置又会让断言默认值的用例失败。测试永远不该碰真实配置。

    自己 ``monkeypatch.setenv`` 设置目录的测试照旧覆盖这里的值。
    """
    if request.module.__name__ in _SETTINGS_PATH_AWARE_MODULES:
        yield
        return
    from krok_helper.settings import SETTINGS_DIR_ENV

    monkeypatch.setenv(
        SETTINGS_DIR_ENV, str(tmp_path_factory.mktemp("app-settings"))
    )
    yield


@pytest.fixture
def windows_update_package(monkeypatch):
    """全量安装和旧版迁移用例使用 Windows x64 包，在其他平台也按该包的布局验证。"""
    from krok_helper.updater_app import main as updater
    from scripts import build_parts

    if updater._IS_WINDOWS and updater.process_arch() == "x64":
        return

    monkeypatch.setattr(updater, "_IS_WINDOWS", True)
    monkeypatch.setattr(updater, "_IS_LINUX", False)
    monkeypatch.setattr(updater, "PRIMARY_APP_EXE_NAME", build_parts.APP_EXE_NAME)
    monkeypatch.setattr(updater, "REQUIRED_ROOT_PAYLOAD", (
        build_parts.APP_EXE_NAME, build_parts.SKIA_RENDERER_EXE_NAME,
        build_parts.SKIA_ICU_DATA_NAME, *build_parts.ROOT_VC_RUNTIME_NAMES,
    ))
    # 启动入口会把安装函数写入 SUG 模块，结束后恢复宿主平台的安装入口。
    monkeypatch.setattr(updater.updater_main, "apply_update", updater._apply_workbench_update)
    monkeypatch.setattr(updater.updater_main, "UPDATER_EXE_NAME", "Updater.exe")
    monkeypatch.setattr(updater.updater_main, "UPDATER_EX_NAME", "UpdaterEx.exe")
