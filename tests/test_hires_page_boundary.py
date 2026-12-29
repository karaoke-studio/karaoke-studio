"""Hi-Res 混流页与外壳之间的边界。

这一页**已经是独立对象**了，边界不再是"清单描述现状"，而是真的封闭：页面能碰到
的外部东西只有构造时注入的 ``_host``，而 ``_host`` 能提供什么由
:class:`~krok_helper.hires.page.HiResHost` 说了算。

所以这里查两件事：
* 页面除了 ``_host`` 不再摸任何外部成员（静态）；
* 它真的能脱离主窗口构造、把素材接进来（动态）—— 这正是对象化换来的东西。
"""

from __future__ import annotations

import ast
import pathlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
from PyQt6.QtGui import QDropEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog

from krok_helper.hires.page import HiResHost, HiResPage
from krok_helper.project_folder import current_project_folder
from krok_helper.settings import AppSettings

PAGE = pathlib.Path(__file__).resolve().parents[1] / "krok_helper" / "hires" / "page.py"


def _fake_host(calls: list) -> SimpleNamespace:
    return SimpleNamespace(
        settings=AppSettings(),
        track_background_task=lambda task: task,
        resolve_ffmpeg_dir=lambda: None,
        resolve_output_name_mode=lambda: "fixed",
        resolve_output_name_templates=lambda: ("{video_name}_on", "{video_name}_off"),
        notify_handoff=lambda title, content: calls.append(("toast", title)),
        open_settings_window=lambda context: calls.append(("settings", context)),
        is_publish_module_visible=lambda: True,
        accept_publish_videos=lambda paths, *, hires: (calls.append(("publish", list(paths), hires)), len(paths))[1],
    )


@pytest.fixture
def page():
    QApplication.instance() or QApplication([])
    calls: list = []
    widget = HiResPage(host=_fake_host(calls))
    yield widget, calls
    widget.deleteLater()


def test_the_page_reaches_outside_only_through_the_host() -> None:
    """静态检查：``self.X`` 里除了自己建的成员和 ``_host``，不该再有别的。"""
    tree = ast.parse(PAGE.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "HiResPage")
    own = {n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    assigned: set[str] = set()
    read: set[str] = set()
    for node in ast.walk(cls):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
            (assigned if isinstance(node.ctx, ast.Store) else read).add(node.attr)

    # QWidget 自己的方法不算外部依赖。
    inherited = {name for name in read if hasattr(HiResPage.__mro__[1], name)}
    outside = read - own - assigned - inherited

    assert not outside, "页面绕过 _host 摸了外部成员：" + "、".join(sorted(outside))


def test_a_fake_host_satisfies_the_contract() -> None:
    assert isinstance(_fake_host([]), HiResHost)


def test_the_page_builds_without_the_main_window(page) -> None:
    """对象化换来的核心能力：不用造主窗口就能有这一页。"""
    widget, _ = page

    assert widget.video_zone is not None
    assert widget.hires_log is not None
    assert not widget.is_busy()
    assert widget.running_tasks() == []


def test_material_handoff_lands_in_the_cards(page) -> None:
    widget, calls = page

    widget.set_video_path(Path("D:/tmp/成片.mp4"))
    widget.set_on_vocal_path(Path("D:/tmp/原唱.flac"))
    accepted = widget.accept_separated_accompaniment(
        [Path("D:/tmp/伴奏1.wav"), Path("D:/tmp/伴奏2.wav")]
    )

    assert widget.video_zone.path == Path("D:/tmp/成片.mp4")
    assert widget.on_vocal_zone.path == Path("D:/tmp/原唱.flac")
    assert len(accepted) == 2
    assert ("toast", "伴奏已交给下一步") in calls


def test_audio_cards_prefer_project_then_dropped_video_then_own_audio(page, tmp_path):
    widget, _ = page
    video = tmp_path / "视频" / "成片.mp4"
    vocal = tmp_path / "原唱" / "原唱.flac"
    backing = tmp_path / "伴奏" / "伴奏.wav"
    for path in (video, vocal, backing):
        path.parent.mkdir()
        path.touch()

    def check_directories(on_dir, off_dir):
        with (
            patch.object(QFileDialog, "getOpenFileName", return_value=("", "")) as single,
            patch.object(QFileDialog, "getOpenFileNames", return_value=([], "")) as multi,
        ):
            QTest.mouseClick(widget.on_vocal_zone, Qt.MouseButton.LeftButton)
            QTest.mouseClick(widget.off_vocal_zone, Qt.MouseButton.LeftButton)
            assert single.call_args.args[2] == str(on_dir)
            assert multi.call_args.args[2] == str(off_dir)

    check_directories("", "")
    widget.set_on_vocal_path(vocal)
    widget.set_off_vocal_path(backing)
    check_directories(vocal.parent, backing.parent)

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(video))])
    widget.video_zone.dropEvent(QDropEvent(
        QPointF(5, 5), Qt.DropAction.CopyAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))
    check_directories(video.parent, video.parent)
    folder = current_project_folder()
    project = folder.create("作品", root=tmp_path)
    check_directories(project, project)
    folder.clear()
    check_directories(video.parent, video.parent)


def test_long_material_paths_fit_a_narrow_workbench(page):
    widget, _ = page
    path = Path("D:/素材") / ("long_folder_name_" * 10) / ("long_file_name_" * 15 + ".mp4")
    widget.resize(988, 665)
    widget.show()
    widget.set_video_path(path)
    QApplication.processEvents()
    assert widget.width() == 988
    assert widget.minimumSizeHint().width() <= 988
    assert widget.video_zone.toolTip() == str(path)
    assert widget.video_zone.name_label.text() == path.name
    assert widget.video_zone.path_label.text() == str(path.parent)
    assert widget.output_dir_label.toolTip() == widget.output_dir_label.text()
    assert not widget.output_dir_label.wordWrap()
    assert widget.video_zone.geometry().bottom() < widget.hires_log.parentWidget().y()


def test_mux_status_and_materials_survive_theme_switches(page):
    from PyQt6.QtGui import QColor
    from krok_helper.theme_workbench import ThemeMode, palette, theme

    widget, _ = page
    widget.resize(988, 665)
    widget.show()
    zone = widget.off_vocal_zone
    tracks = [Path(f"track-{i}.flac") for i in range(12)]
    zone.add_paths(tracks)
    zone._go_to(10, animate=False)
    widget._set_hires_status_color("success")
    widget.hires_progress.setValue(1)
    original = theme.mode
    try:
        for mode in (ThemeMode.DARK, ThemeMode.LIGHT):
            theme.mode = mode
            widget.rerender_after_theme_change()
            QApplication.processEvents()
            assert zone.path == tracks[10]
            assert zone._page_badge.text() == "11 / 12"
            assert zone._page_badge.geometry().right() < zone._remove_badge.x()
            assert zone.title_label.geometry().right() < zone._status_badge.x()
            assert widget.hires_status_label.palette().windowText().color() == QColor(palette().success_text)
            image = widget.hires_progress.grab().toImage()
            assert image.pixelColor(image.rect().center()) == QColor(palette().success_text)
    finally:
        theme.mode = original


def test_retranslate_while_muxing_keeps_inputs_task_and_log(page, tmp_path, monkeypatch):
    from krok_helper import localization

    widget, _ = page
    video = tmp_path / "原唱音频.mp4"
    tracks = [tmp_path / "伴奏.wav", tmp_path / "準備完了.wav"]
    for path in (video, *tracks):
        path.touch()
    widget.set_video_path(video, pre_roll_audio_path=str(tracks[0]))
    widget.add_off_vocal_paths(tracks)
    widget.off_vocal_zone._go_to(1, animate=False)
    widget.pre_roll_edit.setText("1.20")
    widget.set_ffmpeg_dir_text(str(tmp_path))
    task = SimpleNamespace(isRunning=lambda: True)
    widget._task = task
    widget._set_hires_status("处理中…（共 {total} 个输出）", total=2)
    widget.hires_start_button.setEnabled(False)
    widget.hires_log.setPlainText("FFmpeg\n原始日志")
    for language in ("en_US", "ja_JP"):
        catalog = localization.load_catalog(language)
        monkeypatch.setattr(localization, "_catalog", catalog)
        widget.retranslate_ui()
        assert widget.hires_status_label.text() == catalog["HiRes"]["处理中…（共 {total} 个输出）"].format(total=2)
        assert widget.on_vocal_zone.title_label.text() == catalog["HiRes"]["原唱音频"]
        assert widget.off_vocal_zone.name_label.text() == tracks[1].name
        assert widget.video_zone.name_label.text() == video.name
        assert widget.video_zone.path_label.text() == str(tmp_path)
        assert widget.pre_roll_edit.text() == "1.20"
        assert widget.pre_roll_audio_edit.text() == str(tracks[0])
        assert widget.hires_ffmpeg_label.text() == str(tmp_path)
        assert widget.hires_log.toPlainText() == "FFmpeg\n原始日志"
        assert widget.running_tasks() == [task]
        assert not widget.hires_start_button.isEnabled()


@pytest.mark.parametrize("zone_name", ["on_vocal_zone", "video_zone"])
def test_removing_a_single_material_only_clears_its_card(page, tmp_path, zone_name) -> None:
    """实际点击 ×，检查其他卡片，再向刚清空的卡片拖入新素材。"""
    widget, _ = page
    video, vocal = tmp_path / "成片.mp4", tmp_path / "原唱.flac"
    accompaniments = [tmp_path / "伴奏.wav", tmp_path / "和声伴奏.wav"]
    for path in (video, vocal, *accompaniments):
        path.touch()
    empty_output = widget.output_dir_label.text()
    widget.set_video_path(
        video, pre_roll_ms=1200, post_roll_ms=800,
        pre_roll_audio_path=str(accompaniments[0]), post_roll_audio_path=str(accompaniments[1]),
    )
    loaded_output = widget.output_dir_label.text()
    widget.set_on_vocal_path(vocal)
    widget.add_off_vocal_paths(accompaniments)

    zone = getattr(widget, zone_name)
    original = zone.path
    assert not zone._remove_badge.isHidden()
    QTest.mouseClick(zone._remove_badge, Qt.MouseButton.LeftButton)
    assert zone.path is None and zone._remove_badge.isHidden()
    assert original.is_file()
    assert widget.off_vocal_zone.paths == accompaniments

    # 输出目录和前后黑时长、音源都跟随视频，移除原唱时应完整保留。
    if zone is widget.video_zone:
        assert widget.on_vocal_zone.path == vocal
        assert widget.output_dir_label.text() == empty_output
        assert (float(widget.pre_roll_edit.text()), float(widget.post_roll_edit.text())) == (0, 0)
        assert (widget._pre_roll_audio_path, widget._post_roll_audio_path) == (None, None)
        assert (widget.pre_roll_audio_edit.text(), widget.post_roll_audio_edit.text()) == ("", "")
    else:
        assert widget.video_zone.path == video
        assert widget.output_dir_label.text() == loaded_output
        assert (widget.pre_roll_edit.text(), widget.post_roll_edit.text()) == ("1.200", "0.800")
        assert [widget._pre_roll_audio_path, widget._post_roll_audio_path] == accompaniments

    # 一次拖入两个有效文件，单素材卡仍只收第一个，并恢复移除入口。
    replacement = tmp_path / ("替换" + original.suffix)
    replacement.touch()
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in (replacement, original)])
    zone.dropEvent(QDropEvent(
        QPointF(5, 5), Qt.DropAction.CopyAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))
    assert zone.paths == [replacement]
    assert not zone._remove_badge.isHidden()


@pytest.mark.parametrize("multi_format", ["mkv", "mp4"])
def test_multi_track_order_default_names_and_language_follow_the_sources(page, tmp_path, monkeypatch, multi_format):
    from krok_helper import localization
    from krok_helper.errors import ProcessingError

    widget, _ = page
    widget.resize(988, 665)
    widget.show()
    controls = widget.track_controls
    assert not controls.multi and controls.default_combo.isHidden()
    video, vocal, inst, harmony = (
        tmp_path / name for name in ("字幕.mp4", "原唱.wav", "伴奏.flac", "和声+2.flac")
    )
    for path in (video, vocal, inst, harmony):
        path.touch()
    widget.set_video_path(video)
    widget.set_on_vocal_path(vocal)
    assert widget._validate_hires_inputs()["multi_tracks"] is None
    controls.mode.setCurrentIndex(controls.mode.findData(multi_format))
    with pytest.raises(ProcessingError, match="两条音频"):
        widget._validate_hires_inputs()
    widget.accept_separated_accompaniment([inst, harmony, inst])
    assert widget.off_vocal_zone.paths == [inst, harmony]
    assert controls.default_combo.currentData() == vocal
    assert "同一个视频" in widget.off_vocal_zone.hint_label.text()
    controls.default_combo.setCurrentIndex(2)
    controls.edit_button.click()
    editor = controls.editor
    assert editor.isVisible()
    assert editor.rows[harmony].radio.isChecked()
    editor.rows[harmony].name.setText("上移")
    editor.rows[harmony].up.click()
    snapshot = widget._validate_hires_inputs()
    assert snapshot["multi_format"] == multi_format
    assert [track.path for track in snapshot["multi_tracks"]] == [vocal, harmony, inst]
    for language in ("en_US", "ja_JP", "zh_CN"):
        catalog = None if language == "zh_CN" else localization.load_catalog(language)
        monkeypatch.setattr(localization, "_catalog", catalog)
        widget.retranslate_ui()
        QApplication.processEvents()
        assert widget.minimumSizeHint().width() <= 988
        assert controls.mode.currentData() == multi_format
        assert multi_format.upper() in controls.mode.currentText()
        assert ("AAC-LC" in widget.material_hint.text()) == (multi_format == "mp4")
        assert "投稿" not in widget.material_hint.text() and "Bilibili" not in widget.material_hint.text()
        assert editor.rows[harmony].name.text() == "上移"
        assert editor.rows[harmony].up.toolTip() == localization.tr("HiRes", "上移")
        assert editor.rows[vocal].name.placeholderText() == localization.tr("MediaProcessing", "原唱")
        assert controls.default_combo.currentData() == harmony
        assert [track.is_default for track in controls.tracks()] == [False, True, False]
        assert [track.path for track in controls.tracks()] == [vocal, harmony, inst]
    controls.mode.setCurrentIndex(2 if multi_format == "mkv" else 1)
    assert controls.editor is editor and editor.rows[harmony].name.text() == "上移"
    assert controls.default_combo.currentData() == harmony
    editor.rows[harmony].name.setText("新名称")
    assert snapshot["multi_tracks"][1].title == "上移"
    widget.off_vocal_zone._go_to(0, animate=False)
    widget.off_vocal_zone._on_remove_clicked()
    assert controls.default_combo.currentData() == harmony
    assert [track.title for track in controls.tracks()] == ["原唱", "新名称"]
    assert inst not in editor.rows
    editor.rows[vocal].radio.click()
    assert controls.default_combo.currentData() == vocal
    controls.mode.setCurrentIndex(0)
    assert controls.editor is None
    assert widget._validate_hires_inputs()["multi_tracks"] is None
    controls.mode.setCurrentIndex(1)
    assert controls.tracks()[1].title == "新名称"
    widget._clear_hires_inputs()
    assert controls.tracks() == ()
    widget.add_off_vocal_paths([inst, harmony])
    assert controls.tracks()[0].is_default
    assert controls.tracks()[1].title != "新名称"


@pytest.mark.parametrize("multi_format", ["mkv", "mp4"])
def test_multi_track_export_passes_one_frozen_job_to_the_worker(page, tmp_path, monkeypatch, multi_format):
    from krok_helper.hires import page as hires
    widget, _ = page
    video, inst, harmony = (tmp_path / name for name in ("字幕.mp4", "伴奏.wav", "和声.wav"))
    for path in (video, inst, harmony):
        path.touch()
    widget.set_video_path(video, pre_roll_ms=700, post_roll_ms=1200)
    widget.add_off_vocal_paths([inst, harmony])
    mode = widget.track_controls.mode
    mode.setCurrentIndex(mode.findData(multi_format))
    widget.track_controls.default_combo.setCurrentIndex(1)
    widget._host.settings.multi_name_template = "{video_name}_双伴奏"
    monkeypatch.setattr(hires.BackgroundTask, "start", lambda task: None)
    received = {}
    monkeypatch.setattr(hires, "run_pipeline", lambda **kwargs: received.update(kwargs))
    widget.hires_start_button.click()
    task = widget._task
    assert task is not None
    widget.track_controls.mode.setCurrentIndex(0)
    widget.off_vocal_zone.remove_current()
    task._runner(print)
    assert received["off_vocal_paths"] == [inst, harmony]
    assert received["pre_roll_ms"] == 700 and received["post_roll_ms"] == 1200
    assert received["multi_name_template"] == "{video_name}_双伴奏"
    assert received["multi_format"] == multi_format
    assert [track.path for track in received["multi_tracks"] if track.is_default] == [harmony]


def test_roll_timing_handoff_fills_seconds_fields(page) -> None:
    widget, _ = page
    widget.set_video_path(
        Path("D:/tmp/成片.mp4"),
        pre_roll_ms=1200,
        post_roll_ms=800,
        pre_roll_audio_path="D:/tmp/pre.flac",
        post_roll_audio_path="D:/tmp/post.flac",
    )
    assert widget.pre_roll_edit.text() == "1.200"
    assert widget.post_roll_edit.text() == "0.800"
    assert widget._pre_roll_audio_path == Path("D:/tmp/pre.flac")
    assert widget._post_roll_audio_path == Path("D:/tmp/post.flac")
    # 路径文件不存在时路径框为空（实际工作流只会传存在文件）。
    assert widget.pre_roll_audio_edit.text() == ""
    assert widget.post_roll_audio_edit.text() == ""
    # 手动换视频时回到无前后黑，避免把上一片的时长/音源带到新素材上。
    widget.set_video_path(Path("D:/tmp/另一个成片.mp4"))
    assert widget.pre_roll_edit.text() == "0.000"
    assert widget.post_roll_edit.text() == "0.000"
    assert widget._pre_roll_audio_path is None
    assert widget._post_roll_audio_path is None
    assert widget.pre_roll_audio_edit.text() == ""
    assert widget.post_roll_audio_edit.text() == ""


def test_roll_audio_path_fields_and_original_video_tag(page, tmp_path) -> None:
    widget, _ = page
    pre = tmp_path / "pre.flac"
    post = tmp_path / "post.mp4"
    pre.write_bytes(b"pre")
    post.write_bytes(b"post")
    widget.set_video_path(
        Path("D:/tmp/成片.mp4"),
        pre_roll_ms=1000,
        post_roll_ms=500,
        pre_roll_audio_path=str(pre),
        post_roll_audio_path=str(post),
    )
    assert widget.pre_roll_audio_edit.text() == str(pre)
    assert widget.post_roll_audio_edit.text() == str(post)
    # 有显式音频路径时一律用路径，不显示【原视频截取】。
    assert widget.pre_roll_audio_tag.isHidden()
    assert widget.post_roll_audio_tag.isHidden()

    # 没有路径时才从原视频截取，并显示标记。
    widget.set_video_path(Path("D:/tmp/无音频路径成片.mp4"))
    assert widget.pre_roll_audio_edit.text() == ""
    assert widget.post_roll_audio_edit.text() == ""
    assert not widget.pre_roll_audio_tag.isHidden()
    assert not widget.post_roll_audio_tag.isHidden()
    assert widget.pre_roll_audio_tag.text() == "原视频截取"


def test_the_page_does_not_import_the_shell() -> None:
    tree = ast.parse(PAGE.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}

    assert not any(m == "krok_helper.gui_qt" or m.startswith("krok_helper.gui_qt.") for m in imported)


def test_the_shell_still_satisfies_the_workflow_contract() -> None:
    """外壳把转交入口转调给本页，对外契约不变。"""
    from krok_helper.gui_qt import KrokHelperQtApp
    from krok_helper.workflow_host import WorkflowHost

    assert issubclass(KrokHelperQtApp, WorkflowHost)


@pytest.mark.parametrize("publish_visible", [False, True])
@pytest.mark.parametrize("mode", ["separate", "mkv", "mp4"])
def test_export_completion_uses_the_started_mode(page, tmp_path, monkeypatch, qtbot, publish_visible, mode):
    """三种任务都只导出一个文件，完成前切换模式也不应改变交接行为。"""
    from krok_helper.hires import page as hires
    from krok_helper.subtitle_render.frontend.dialogs import fluent_dialogs

    widget, calls = page
    widget._host.is_publish_module_visible = lambda: publish_visible
    video, vocal, backing = (tmp_path / name for name in ("字幕.mp4", "原唱.wav", "伴奏.wav"))
    for path in (video, vocal, backing):
        path.touch()
    widget.set_video_path(video)
    widget.set_on_vocal_path(vocal)
    if mode != "separate":
        widget.set_off_vocal_path(backing)
    combo = widget.track_controls.mode
    combo.setCurrentIndex(combo.findData(mode))
    output = tmp_path / "导出" / ("成片.mp4" if mode == "mp4" else "成片.mkv")
    monkeypatch.setattr(hires, "run_pipeline", lambda **kwargs: [output])
    monkeypatch.setattr(hires, "play_completion_sound", lambda: None)
    opened, shown = [], []
    monkeypatch.setattr(hires, "open_in_explorer", opened.append)

    def show(parent, title, content, buttons=None, **kwargs):
        shown.append((title, content, buttons))
        return 0

    monkeypatch.setattr(fluent_dialogs, "fluent_info", show)
    monkeypatch.setattr(fluent_dialogs, "fluent_choice", show)
    widget.hires_start_button.click()
    combo.setCurrentIndex(combo.findData("mkv" if mode == "separate" else "separate"))
    qtbot.waitUntil(lambda: widget._task is None)

    assert len(shown) == 1
    title, content, buttons = shown[0]
    assert str(output) in content
    if mode == "separate":
        assert title == "Hi-Res 导出完成"
        assert buttons == (["去 B 站投稿", "确定"] if publish_visible else None)
        assert calls == ([("publish", [output], True)] if publish_visible else [])
        assert not opened
    else:
        assert mode.upper() in title and ("非 Hi-Res" in title) == (mode == "mp4")
        assert "投稿" not in content
        assert buttons == ["打开输出目录", "关闭"]
        assert opened == [output.parent]
        assert not calls


def test_multi_track_completion_can_be_retranslated_and_closed_without_opening(page, tmp_path, monkeypatch):
    from krok_helper import localization
    from krok_helper.hires import page as hires
    from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import FluentMessageDialog

    widget, calls = page
    output = tmp_path / "原唱{title}.mkv"
    monkeypatch.setattr(hires, "play_completion_sound", lambda: None)
    monkeypatch.setattr(hires, "open_in_explorer", calls.append)

    def dismiss(dialog):
        for language in ("en_US", "ja_JP", "zh_CN"):
            catalog = None if language == "zh_CN" else localization.load_catalog(language)
            monkeypatch.setattr(localization, "_catalog", catalog)
            QApplication.sendEvent(dialog, QEvent(QEvent.Type.LanguageChange))
            assert dialog.titleLabel.text() == localization.tr("HiRes", "多音轨 MKV 导出完成（Hi-Res）")
            assert dialog.content == localization.tr("HiRes", "文件已成功导出：\n{lines}").format(lines=output)
            assert dialog.yesButton.text() == localization.tr("HiRes", "打开输出目录")
            assert dialog.cancelButton.text() == localization.tr("HiRes", "关闭")
        dialog.cancelButton.click()
        return dialog.result()

    monkeypatch.setattr(FluentMessageDialog, "exec", dismiss)
    widget._finish_hires_success([output], multi_format="mkv")
    assert not calls
