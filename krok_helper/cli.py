from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from krok_helper.stdio import configure_utf8_stdio


configure_utf8_stdio()

from krok_helper.errors import ProcessingError
from krok_helper.pipeline import (
    AudioTrack,
    DEFAULT_OFF_NAME_TEMPLATE,
    DEFAULT_ON_NAME_TEMPLATE,
    MULTI_FORMATS,
    OUTPUT_NAME_MODE_FIXED,
    OUTPUT_NAME_MODE_TEMPLATE,
    OUTPUT_NAME_MODE_VIDEO_NAME,
    run_pipeline,
    suggested_track_titles,
)
from krok_helper.settings import load_app_settings
from krok_helper.startup_trace import install_qt_message_capture, mark as trace
from krok_helper.windows import enable_high_dpi_awareness, set_explicit_app_user_model_id

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QApplication


log = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="卡拉 OK 字幕视频一键 Hi-Res 生成工具")
    parser.add_argument(
        "project",
        nargs="?",
        type=Path,
        help="项目文件（支持 .sug 和 .yurika）",
    )
    parser.add_argument("--video", type=Path, help="字幕视频路径")
    parser.add_argument("--on-audio", type=Path, help="原唱无损音频路径")
    parser.add_argument("--off-audio", type=Path, action="append", help="伴奏音频路径，可重复指定")
    parser.add_argument("--multi-track", action="store_true", help="把所有音频按原唱、伴奏的顺序封装到同一个视频")
    parser.add_argument("--multi-format", choices=MULTI_FORMATS, help="多音轨格式，默认 MKV 无损，MP4 使用 AAC 兼容播放")
    parser.add_argument("--default-track", type=int, help="多音轨模式下默认播放的音轨编号，从 1 开始")
    parser.add_argument("--multi-name-template", help="多音轨文件名模板，仅支持 {video_name}")
    parser.add_argument("--output-dir", type=Path, help="输出目录，可选，默认使用字幕视频所在目录")
    parser.add_argument(
        "--ffmpeg-dir",
        type=Path,
        help="ffmpeg 所在目录，可选。系统 PATH 优先，找不到时再回退到这里。",
    )
    parser.add_argument(
        "--output-name-mode",
        choices=[OUTPUT_NAME_MODE_FIXED, OUTPUT_NAME_MODE_TEMPLATE, OUTPUT_NAME_MODE_VIDEO_NAME],
        help="输出文件命名模式，可选 fixed、template 或 video_name。",
    )
    parser.add_argument("--on-name-template", help="原唱输出模板，支持 {video_name}，不需要写 .mkv")
    parser.add_argument("--off-name-template", help="伴奏输出模板，支持 {video_name}，不需要写 .mkv")
    parser.add_argument("--gui", action="store_true", help="强制启动图形界面")
    parser.add_argument("--package-updater-smoke", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--package-spawn-smoke", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--package-ai-timing-smoke", type=Path, metavar="PYTHON", help=argparse.SUPPRESS)
    parser.add_argument("--package-skia-smoke", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--package-audio-smoke", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--package-multimedia-smoke", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--package-media-smoke", type=Path, metavar="DIR", help=argparse.SUPPRESS)
    parser.add_argument("--youtube-web-login", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--youtube-login-request", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--youtube-login-mode", choices=("default", "firefox"), default="default", help=argparse.SUPPRESS)
    parser.add_argument("--youtube-login-smoke", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.multi_format and not args.multi_track:
        parser.error("--multi-format 需要同时指定 --multi-track。")
    return args


def run_cli(args: argparse.Namespace) -> int:
    if args.video is None or (args.on_audio is None and args.off_audio is None):
        raise ProcessingError("命令行模式至少需要提供 --video，以及 --on-audio 或 --off-audio 中的一个。")

    saved_settings = load_app_settings()
    output_name_mode = args.output_name_mode or saved_settings.output_name_mode
    on_name_template = args.on_name_template or saved_settings.on_name_template or DEFAULT_ON_NAME_TEMPLATE
    off_name_template = (
        args.off_name_template or saved_settings.off_name_template or DEFAULT_OFF_NAME_TEMPLATE
    )
    ffmpeg_dir = args.ffmpeg_dir.expanduser() if args.ffmpeg_dir else None
    if ffmpeg_dir is None and saved_settings.ffmpeg_dir.strip():
        ffmpeg_dir = Path(saved_settings.ffmpeg_dir).expanduser()

    def logger(message: str) -> None:
        log.info("CLI 处理: %s", message)
        print(message)

    vocal = args.on_audio.expanduser() if args.on_audio else None
    backing = [path.expanduser() for path in args.off_audio or ()]
    # 命令行只显式启用多音轨，避免上一次图形界面的选择改变旧脚本的输出。
    multi_tracks = None
    if args.multi_track:
        titles = suggested_track_titles(vocal, backing)
        default = args.default_track if args.default_track is not None else 1
        if not 1 <= default <= len(titles):
            raise ProcessingError("默认音轨编号超出范围，请从 1 开始按输入顺序指定。")
        multi_tracks = [
            AudioTrack(path, title, index == default)
            for index, (path, title) in enumerate(titles.items(), 1)
        ]
    elif args.default_track is not None or args.multi_name_template is not None:
        raise ProcessingError("请同时指定 --multi-track 以启用多音轨导出。")
    outputs = run_pipeline(
        video_path=args.video.expanduser(),
        on_vocal_path=vocal,
        off_vocal_paths=backing,
        multi_tracks=multi_tracks,
        multi_format=args.multi_format or "mkv",
        multi_name_template=args.multi_name_template or saved_settings.multi_name_template,
        output_dir=args.output_dir.expanduser() if args.output_dir else None,
        ffmpeg_dir=ffmpeg_dir,
        output_name_mode=output_name_mode,
        on_name_template=on_name_template,
        off_name_template=off_name_template,
        logger=logger,
    )
    print("输出文件:")
    for output in outputs:
        print(output)
    return 0


def run_gui(args: argparse.Namespace) -> int:
    log.info("开始初始化 GUI")
    trace("gui.enter")
    enable_high_dpi_awareness()
    set_explicit_app_user_model_id("KaraokeStudio.Desktop")
    # 抄一份 Qt 自己的消息：qFatal 会当场 abort 掉进程，而无控制台的 GUI 构建里
    # 那句话只会流向 OutputDebugString，没人接就等于没发生过。
    install_qt_message_capture()
    from krok_helper.logging_config import install_font_diagnostics
    from krok_helper.subtitle_render.frontend.preview.quick_graphics_api import select_quick_graphics_api

    install_font_diagnostics()
    # A user can enable Skia later in this session. Select Quick's graphics API
    # before any native window exists; this creates no GPU device and does not
    # select the subtitle rendering backend.
    select_quick_graphics_api()
    qt_app = QApplication.instance() or QApplication(sys.argv)
    from krok_helper.app_event_hub import app_event_hub
    from strange_uta_game.frontend.app_events import set_event_subscriber
    from strange_uta_game.frontend.dialog_policy import install_frameless_native_sibling_guard

    set_event_subscriber(qt_app, app_event_hub(qt_app).subscribe)

    # The host owns QApplication: opt in before the splash or any native
    # dialog can promote the custom title bar and page stack to native siblings.
    install_frameless_native_sibling_guard(qt_app)
    from strange_uta_game.frontend.middle_autoscroll import install_middle_autoscroll

    # Browser-style middle-button autoscroll for every scrollable view, the
    # embedded timing page's lyric preview included.
    install_middle_autoscroll(qt_app)
    install_font_diagnostics(qt_app)
    trace("gui.qapplication_ready")
    from krok_helper.localization import apply_language
    from krok_helper.macos_file_dialog import install_file_dialog_edit_menu
    from krok_helper.ui_kit import workbench_ui_fonts
    startup_settings = load_app_settings()
    if args.multi_track:
        startup_settings.hires_multi_track = True
        startup_settings.hires_multi_format = args.multi_format or "mkv"
    if args.default_track is not None:
        startup_settings.hires_default_track = max(0, args.default_track - int(args.on_audio is not None))
    if args.multi_name_template:
        startup_settings.multi_name_template = args.multi_name_template
    apply_language(startup_settings.ui_language)
    install_file_dialog_edit_menu(qt_app)
    workbench_ui_fonts().set_family(startup_settings.ui_font_family)
    from krok_helper.startup_splash import StartupSplashWindow

    splash = StartupSplashWindow()
    splash.show()
    qt_app.processEvents()
    trace("gui.splash_shown")

    def report_startup_progress(percent: int, stage: str) -> None:
        # progress 动画和文本重绘都依赖主线程让出，构造期没有事件循环，
        # 必须在这里 processEvents 才能真正画出来。
        splash.set_progress(percent, stage)
        qt_app.processEvents()

    try:
        report_startup_progress(4, "正在应用界面主题")
        # 在 ``MainWindow()`` 构造**之前**就把主题 settle 到目标模式 ——
        # 这样窗口首次绘制即正确颜色，避免"浅色闪一帧"。
        # theme_workbench 必须在 QApplication 之后 import（SUG theme 单例
        # 构造期会装平台监听器）。
        from krok_helper.theme_workbench import apply_settings_theme

        apply_settings_theme(startup_settings)
        trace("gui.theme_applied")

        # gui_qt is intentionally imported only after the splash is visible;
        # importing it initializes most UI dependencies and can take noticeable time.
        report_startup_progress(12, "正在加载界面框架")
        from krok_helper.gui_qt import (
            KrokHelperQtApp,
            _install_global_excepthook,
            load_taskbar_icon,
        )

        trace("gui.workbench_imported")
        _install_global_excepthook()

        app_icon = load_taskbar_icon()
        # Keep the system-rendered bundle icon in the Dock for macOS builds.
        if app_icon is not None and not (
            sys.platform == "darwin" and getattr(sys, "frozen", False)
        ):
            qt_app.setWindowIcon(app_icon)
        # 构造起点的「正在初始化工作台 (32%)」由 KrokHelperQtApp 自身上报。
        window = KrokHelperQtApp(
            startup_progress=report_startup_progress, defer_pages=True,
            startup_settings=startup_settings,
        )
        # Tear down the CLI-owned widget tree while Qt and the Python
        # callbacks are still alive, including partially constructed pages.
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        trace("gui.main_window_built")
        if args.video:
            window.set_video_path(args.video.expanduser())
        if args.on_audio:
            window.set_on_vocal_path(args.on_audio.expanduser())
        if args.off_audio:
            window.add_off_vocal_paths([path.expanduser() for path in args.off_audio])
        if args.ffmpeg_dir:
            window.set_ffmpeg_dir(args.ffmpeg_dir.expanduser())
        if args.output_name_mode:
            window.set_output_name_mode(args.output_name_mode)
        if args.on_name_template or args.off_name_template:
            window.set_output_name_templates(
                args.on_name_template or DEFAULT_ON_NAME_TEMPLATE,
                args.off_name_template or DEFAULT_OFF_NAME_TEMPLATE,
            )
        window.show()
        report_startup_progress(100, "启动完成")
        trace("gui.main_window_shown")
        log.info("主窗口已显示，进入 Qt 事件循环")
        splash.finish()
        watchdog = None
        try:
            from krok_helper.ui_watchdog import install_ui_watchdog

            watchdog = install_ui_watchdog(qt_app)
        except Exception:
            log.exception("启动 UI 心跳看门狗失败")
        try:
            if args.project:
                startup_project = args.project.expanduser()
                QTimer.singleShot(
                    0,
                    lambda path=startup_project: window.open_project_file(path),
                )
            exit_code = qt_app.exec()
            trace("gui.event_loop_exited", f"exit_code={exit_code}")
            log.info("Qt 事件循环结束 exit_code=%s", exit_code)
            return exit_code
        finally:
            if watchdog is not None:
                watchdog.stop()
    except Exception as exc:
        trace("gui.failed", f"{type(exc).__name__}: {exc}")
        log.exception("GUI 初始化或运行失败")
        splash.close()
        raise


def main() -> int:
    args = parse_args()
    if args.youtube_web_login:
        if args.youtube_login_request is None:
            return 2
        from krok_helper.video_download.youtube_login_window import main as login_main
        login_args = ["--request", str(args.youtube_login_request), "--mode", args.youtube_login_mode]
        if args.youtube_login_smoke:
            login_args.append("--smoke")
        return login_main(login_args)
    if args.package_updater_smoke:
        from krok_helper.updater.macos_metadata import verify_bundled_sparkle

        verify_bundled_sparkle()
        print("macOS 更新框架加载检查通过。")
        return 0
    if args.package_spawn_smoke:
        from krok_helper.package_smoke import run_spawn_smoke

        return run_spawn_smoke()
    if args.package_ai_timing_smoke is not None:
        from krok_helper.package_smoke import run_ai_timing_smoke

        return run_ai_timing_smoke(args.package_ai_timing_smoke)
    if args.package_skia_smoke:
        from krok_helper.package_smoke import run_skia_subtitle_smoke

        return run_skia_subtitle_smoke()
    if args.package_audio_smoke:
        from krok_helper.package_smoke import run_audio_smoke

        return run_audio_smoke()
    if args.package_multimedia_smoke:
        from krok_helper.package_smoke import run_multimedia_smoke

        return run_multimedia_smoke()
    if args.package_media_smoke is not None:
        from krok_helper.package_smoke import run_media_smoke

        return run_media_smoke(args.package_media_smoke)
    cli_requested = args.video is not None and (args.on_audio is not None or args.off_audio is not None)

    if cli_requested and not args.gui:
        try:
            return run_cli(args)
        except ProcessingError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    # frozen 安装内兜底清理更新遗留的 .bak 备份（非 frozen 直接 no-op），
    # 尽力而为、异常全吞，绝不影响启动。
    from krok_helper.updater.installer import cleanup_update_residue

    cleanup_update_residue()
    return run_gui(args)
