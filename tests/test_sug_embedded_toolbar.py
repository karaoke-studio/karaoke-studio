import os
from pathlib import Path
import subprocess
import sys

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication, QStyle, QStyleOptionButton, QVBoxLayout, QWidget

from krok_helper.localization import apply_language
from krok_helper.qfluent_compat import apply_qfluent_menu_lifetime_patch
from krok_helper.sug_compat import fit_embedded_editor_toolbar
from strange_uta_game.frontend.editor.timing.toolbar import EditorToolBar


def test_editor_toolbar_wraps_after_retranslation_without_losing_actions_or_offset(tmp_path):
    # Qt and Fluent install process-wide fonts and translators while switching.
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root), "KARAOKE_STUDIO_SETTINGS_DIR": str(tmp_path),
           "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([sys.executable, __file__], cwd=root, env=env, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise_toolbar():
    app = QApplication([])
    apply_qfluent_menu_lifetime_patch()
    window = QWidget()
    layout = QVBoxLayout(window)
    toolbar = EditorToolBar(window)
    layout.addWidget(toolbar)
    fit_embedded_editor_toolbar(toolbar)
    new_project = QSignalSpy(toolbar.new_project_clicked)
    fulltext = QSignalSpy(toolbar.open_fulltext_clicked)
    offsets = QSignalSpy(toolbar.offset_changed)
    window.show()
    try:
        for language, draft in (("en_US", "-432"), ("ja_JP", ""), ("zh_CN", "75")):
            toolbar.edit_offset.setText(draft)
            apply_language(language)
            for _ in range(5):
                app.processEvents()
            assert toolbar.edit_offset.text() == draft
            buttons = (toolbar.btn_load, toolbar.btn_edit, toolbar.btn_ruby, toolbar.btn_singer,
                       toolbar.btn_fulltext, toolbar.btn_timestamp, toolbar.btn_ai_timing)
            for width in (1109, 2400, 1109):
                window.resize(width, 200)
                for _ in range(5):
                    app.processEvents()
                for button in buttons:
                    option = QStyleOptionButton()
                    button.initStyleOption(option)
                    text_area = button.style().subElementRect(
                        QStyle.SubElement.SE_PushButtonContents, option, button
                    )
                    assert text_area.width() >= button.fontMetrics().horizontalAdvance(button.text())
                    assert toolbar.rect().contains(button.geometry())
                assert (buttons[0].y() == buttons[-1].y()) == (width == 2400)
                assert toolbar.rect().contains(toolbar.edit_offset.geometry())
            count = len(new_project)
            QTest.mouseClick(toolbar.btn_load, Qt.MouseButton.LeftButton)
            menu = toolbar.btn_load.menu()
            assert menu.isVisible()
            action = menu.view.item(0)
            QTest.mouseClick(menu.view.viewport(), Qt.MouseButton.LeftButton,
                             pos=menu.view.visualItemRect(action).center())
            assert len(new_project) == count + 1
            count = len(fulltext)
            QTest.mouseClick(toolbar.btn_fulltext, Qt.MouseButton.LeftButton)
            assert len(fulltext) == count + 1
            toolbar.edit_offset.setText("-275")
            QTest.keyClick(toolbar.edit_offset, Qt.Key.Key_Return)
            assert offsets and offsets[-1] == [-275]
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    _exercise_toolbar()
