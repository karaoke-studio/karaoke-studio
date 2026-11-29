"""Run the native Quick preview prototype against a real project or a small sample."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description='独立渲染线程预览原型')
    parser.add_argument('project', nargs='?', type=Path, help='要预览的 .yurika 工程')
    parser.add_argument('--start', type=int, default=0, help='起始位置（毫秒）')
    parser.add_argument('--smoke', type=float, default=0, help='指定秒数后自动退出')
    parser.add_argument('--no-background', action='store_true', help='只预览字幕')
    parser.add_argument('--render-loop', choices=('threaded', 'basic'), default='threaded', help='用于对照渲染线程')
    args = parser.parse_args()
    os.environ['QSG_RENDER_LOOP'] = args.render_loop
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    from krok_helper.subtitle_render.frontend.preview.quick_graphics_api import select_quick_graphics_api
    select_quick_graphics_api()
    from PyQt6.QtCore import QCoreApplication, QEvent, QThreadPool, QTimer
    from PyQt6.QtWidgets import QApplication, QWidget
    from krok_helper.subtitle_render.frontend.preview.skia_threaded_player import SkiaThreadedPlayer
    from krok_helper.subtitle_render.domain.models import Style, style_from_dict
    from krok_helper.subtitle_render.domain.timing import TimingTrack, TimingLine, TimingChar
    from krok_helper.subtitle_render.domain.background import BackgroundSource
    from krok_helper.subtitle_render.project.store import load_render_project
    from krok_helper.subtitle_render.project.load import apply_track_project_data
    from krok_helper.subtitle_render.sources.loader import SubtitleSourceLoader

    app = QApplication([])
    owner = QWidget()
    window = SkiaThreadedPlayer(owner)
    errors, frames = [], []
    window.failed.connect(lambda error: (errors.append(error), print(error, file=sys.stderr, flush=True)))
    window.frame_submitted.connect(lambda *frame: frames.append(frame))
    if args.project:
        data = load_render_project(args.project)
        track = SubtitleSourceLoader.load_file(Path(data['subtitle_path']))
        style = style_from_dict(data['style'])
        apply_track_project_data(track, style, data)
        extras = []
        for item in data.get('extra_subtitle_sources') or ():
            source = SubtitleSourceLoader.load_file(Path(item['path']))
            apply_track_project_data(source, style, item)
            extras.append(source)
        screen = data.get('screen') or {}
        window.set_source(track, style, width=int(screen.get('width', 1920)),
                          height=int(screen.get('height', 1080)), extra_tracks=extras)
        window.controls.title_text = args.project.stem
        if not args.no_background:
            payload = data.get('background') or {'kind': 'video', 'path': data.get('video_path')}
            background = BackgroundSource(**{key: value for key, value in payload.items()
                if key in BackgroundSource.__dataclass_fields__})
            window.set_background_source(background)
            media = background.path if background.kind == 'video' else data.get('audio_path')
            if media: window.transport.set_audio_source(Path(media))
    else:
        track = TimingTrack(lines=[TimingLine(chars=[TimingChar(text, 1000+i*250)
            for i, text in enumerate('Skia preview')], end_ms=5000)])
        window.set_source(track, Style(font_family='Arial' if sys.platform == 'win32' else 'DejaVu Sans'), duration_ms=8000)
    window.transport.set_time(args.start)
    window.show()
    if args.smoke: QTimer.singleShot(round(args.smoke*1000), window.request_close)
    try:
        result = app.exec()
        if args.smoke:
            print(f'frames={len(frames)} errors={len(errors)}', flush=True)
            if not frames or errors: result = 1
        return result
    finally:
        window.shutdown()
        QThreadPool.globalInstance().waitForDone(10000)
        window.deleteLater()
        owner.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


if __name__ == '__main__':
    raise SystemExit(main())
