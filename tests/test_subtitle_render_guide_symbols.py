from __future__ import annotations

from dataclasses import replace

import pytest
from PyQt6.QtCore import (
    QObject,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QImage,
)
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QAbstractItemView, QApplication, QDialog

from krok_helper.subtitle_render.frontend.dialogs import guide_replacement as guide_replacement_module
from krok_helper.subtitle_render.frontend.editor import lyrics_list as lyrics_list_module
from krok_helper.subtitle_render.frontend import main_window as main_window_module
from krok_helper.subtitle_render.frontend.dialogs.guide_replacement import (
    GuidePrefixReplaceDialog,
    GuideRoleSchemeDialog,
    detect_guide_prefix_matches,
    guide_marker_options,
    replacement_symbol_for_match,
)
from krok_helper.subtitle_render.frontend.editor.lyrics_list import _CharRoleDialog
from krok_helper.subtitle_render.frontend.editor.lyrics_list import (
    COL_CONTENT,
    LyricsPanel,
    _line_content_text,
)
from krok_helper.subtitle_render.frontend.main_window import (
    SubtitleRenderWindow,
    _GuideSymbolSettingsDialog,
)
from krok_helper.subtitle_render.domain.timing import assign_role_to_track_rows
from krok_helper.subtitle_render.engine.guide.metrics import vector_glyph_width
from krok_helper.subtitle_render.engine.guide.semantics import guide_symbol_is_bitmap
from krok_helper.subtitle_render.sources.guide_symbols import (
    GuideSymbolImportError,
    guide_symbol_path,
    import_bitmap_guide_symbol,
    import_svg_guide_symbol,
    is_vector_guide_symbol_file,
)
from krok_helper.subtitle_render.domain.models import (
    GuideSymbol,
    Style,
    SubtitleStyleScheme,
    TimingChar,
    TimingLine,
    TimingTrack,
    guide_symbol_from_dict,
    guide_symbol_has_visual,
    guide_symbol_role_labels,
    guide_symbol_to_dict,
    guide_symbol_with_role_labels,
)
from krok_helper.subtitle_render.native.protocol import bitmap_guide_to_ir
from krok_helper.subtitle_render.project.store import project_payload
from krok_helper.subtitle_render.project.load import apply_track_project_data


class _ApplyingDialogStub(QObject):
    """Apply during the open dialog, then close with no acceptance rollback."""

    applyRequested = pyqtSignal()
    roleSchemeApplyRequested = pyqtSignal(object, str)

    def __init__(self, *_args, **_kwargs):
        super().__init__()

    def exec(self):
        self.applyRequested.emit()
        return QDialog.DialogCode.Rejected

    def refresh_matches(self, *, preserve_selection=False):
        pass


@pytest.fixture(autouse=True)
def _isolated_bitmap_settings_memory():
    """每个用例从空的导唱符对话框记忆开始。

    ``guide_symbol_from_bitmap_dialog`` 确认后会写全局
    ``_BITMAP_SETTINGS_MEMORY``（真实使用中跨对话框预填就是要这个行为）。
    用例之间不隔离时，上一个用例设置过的图片路径会被下一个用例新建的
    对话框预填，使依赖「初始为空」的断言随执行顺序失败。
    """
    guide_replacement_module.remember_bitmap_settings({})
    yield
    guide_replacement_module.remember_bitmap_settings({})


def _symbol(tmp_path, *, duration_ms: int = 1000, count: int = 1) -> GuideSymbol:
    path = tmp_path / "lead.svg"
    path.write_text(
        '<svg viewBox="0 0 100 100">'
        '<g transform="translate(5 0)">'
        '<path d="M5 50 L85 10 L65 50 L85 90 Z"/>'
        "</g></svg>",
        encoding="utf-8",
    )
    return import_svg_guide_symbol(path, duration_ms=duration_ms, count=count)


def _bitmap_symbol(tmp_path, *, color: str = "#FF0000") -> GuideSymbol:
    image_path = tmp_path / "avatar.png"
    image = QImage(12, 8, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(color))
    assert image.save(str(image_path))
    return GuideSymbol(
        name="avatar",
        kind="bitmap",
        bitmap_before_path=str(image_path),
        bitmap_zoom_percent=100,
        bitmap_no_decor=True,
        prefix_timing="anchored",
    )


def _write_png(path, color: str = "#FF0000") -> str:
    image = QImage(10, 6, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(color))
    assert image.save(str(path))
    return str(path)


def test_line_content_text_marks_bitmap_inline_symbols(tmp_path):
    """@Emoji 位图头像（无 path_commands）在歌词列表内容列也显示 ◆ 占位，
    不能把原始触发标签【演唱者名】当正文漏出来。"""
    symbol = _bitmap_symbol(tmp_path)
    line = TimingLine(
        chars=[
            TimingChar("【A】", 1000, role_label="A"),
            TimingChar("あ", 1000, role_label="A"),
        ],
        end_ms=1500,
        inline_guide_symbols={0: symbol},
    )

    assert _line_content_text(line) == "◆あ"


def test_char_chips_paint_bitmap_avatar_thumbnail(qapp, tmp_path):
    """逐字符角色对话框的字符块必须画出 @Emoji 头像缩略图（不再整块空白）。"""
    image_path = tmp_path / "avatar.png"
    image = QImage(24, 16, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(255, 0, 0, 255))
    assert image.save(str(image_path))
    view = lyrics_list_module._CharChipsView(
        ["【A】", "あ"],
        ["A", "A"],
        Style(),
        vector_symbols=[
            GuideSymbol(kind="bitmap", bitmap_before_path=str(image_path)),
            None,
        ],
    )
    view.resize(2 * view._CHIP_W + view._GAP, view._CHIP_H)

    canvas = QImage(view.size(), QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    view.render(canvas)

    red = sum(
        1
        for y in range(canvas.height())
        for x in range(canvas.width())
        if canvas.pixelColor(x, y).red() > 180
        and canvas.pixelColor(x, y).green() < 80
        and canvas.pixelColor(x, y).blue() < 80
    )
    assert red > 10


def test_char_chips_paint_placeholder_for_blank_bitmap(qapp, tmp_path):
    """全透明分色占位图没有可见内容：字符块退 ◆ 占位，不能什么都不画。"""
    image_path = tmp_path / "blank.png"
    image = QImage(1, 1, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(0, 0, 0, 0))
    assert image.save(str(image_path))
    view = lyrics_list_module._CharChipsView(
        ["【A】"],
        ["A"],
        Style(),
        vector_symbols=[
            GuideSymbol(kind="bitmap", bitmap_before_path=str(image_path)),
        ],
    )
    view.resize(view._CHIP_W, view._CHIP_H)

    canvas = QImage(view.size(), QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    view.render(canvas)

    visible = sum(
        1
        for y in range(canvas.height())
        for x in range(canvas.width())
        if canvas.pixelColor(x, y).alpha() > 0
    )
    # ◆ 文字 + chip 边框都算可见内容；纯空白（旧行为）远低于此
    assert visible > 30


def _count_red_pixels(image: QImage) -> int:
    count = 0
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.red() > 220 and color.green() < 40 and color.blue() < 40:
                count += 1
    return count


def test_svg_import_becomes_embedded_glyph_outline(tmp_path):
    symbol = _symbol(tmp_path)
    bounds = guide_symbol_path(symbol).boundingRect()

    assert symbol.name == "lead"
    assert symbol.duration_ms == 1000
    assert symbol.path_commands
    assert 0 < bounds.width() <= symbol.units_per_em
    assert 0 < bounds.height() <= symbol.units_per_em

    restored = guide_symbol_from_dict(guide_symbol_to_dict(symbol))
    assert restored == symbol


def test_bitmap_guide_symbol_round_trips_optional_fields(tmp_path):
    symbol = replace(
        _bitmap_symbol(tmp_path),
        bitmap_after_path=str(tmp_path / "after.png"),
        bitmap_zoom_percent=75,
        bitmap_fix_size=True,
        bitmap_force_wipe_decor=True,
        bitmap_margin_left_px=3,
        bitmap_margin_right_px=-12,
        bitmap_margin_bottom_px=4,
    )

    restored = guide_symbol_from_dict(guide_symbol_to_dict(symbol))

    assert restored == symbol


def test_bitmap_guide_import_wraps_before_and_after_images(tmp_path):
    before = _write_png(tmp_path / "before.png", "#FF0000")
    after = _write_png(tmp_path / "after.png", "#0000FF")

    symbol = import_bitmap_guide_symbol(before, after, duration_ms=800, count=2)

    assert symbol.kind == "bitmap"
    assert symbol.name == "before"
    assert symbol.bitmap_before_path == before
    assert symbol.bitmap_after_path == after
    assert symbol.duration_ms == 800
    assert symbol.count == 2
    assert not symbol.path_commands

    after_only = import_bitmap_guide_symbol(None, after)
    assert after_only.kind == "bitmap"
    assert after_only.bitmap_before_path is None
    assert after_only.bitmap_after_path == after
    assert after_only.name == "after"

    with pytest.raises(GuideSymbolImportError):
        import_bitmap_guide_symbol(None, None)
    with pytest.raises(GuideSymbolImportError):
        import_bitmap_guide_symbol(tmp_path / "missing.png", None)


def test_before_only_bitmap_guide_after_transparent_option(tmp_path):
    """走字后留空默认沿用走字前图片；勾选「走字后透明」才唱过后透明，并随存档保留。"""
    before = _write_png(tmp_path / "before.png", "#FF0000")
    after = _write_png(tmp_path / "after.png", "#0000FF")

    plain = import_bitmap_guide_symbol(before, None)
    assert plain.bitmap_after_transparent is False
    assert "bitmap_after_transparent" not in guide_symbol_to_dict(plain)

    clearing = import_bitmap_guide_symbol(before, None, after_transparent=True)
    assert clearing.bitmap_after_transparent is True
    assert guide_symbol_to_dict(clearing)["bitmap_after_transparent"] is True
    assert guide_symbol_from_dict(guide_symbol_to_dict(clearing)) == clearing
    assert bitmap_guide_to_ir(clearing)["after_transparent"] is True

    # An after image always wins: the option has nothing to clear.
    both = import_bitmap_guide_symbol(before, after, after_transparent=True)
    assert both.bitmap_after_transparent is False
    assert bitmap_guide_to_ir(replace(both, bitmap_after_transparent=True))["after_transparent"] is False


def test_after_transparent_check_follows_after_image(tmp_path):
    guide_replacement_module.remember_bitmap_settings({})
    before = _write_png(tmp_path / "before.png", "#FF0000")
    dialog = guide_replacement_module.GuideBitmapSettingsDialog(before_path=before)
    check = dialog.options_row.after_transparent_check

    assert check.isEnabled() and not check.isChecked()
    check.setChecked(True)
    symbol = guide_replacement_module.guide_symbol_from_bitmap_dialog(dialog)
    assert symbol is not None and symbol.bitmap_after_transparent is True
    assert guide_replacement_module.last_bitmap_settings()["after_transparent"] is True

    dialog.after_edit.setText(str(tmp_path / "after.png"))
    assert not check.isEnabled() and check.isChecked()
    dialog.after_clear_button.click()
    assert check.isEnabled()
    dialog.close()
    guide_replacement_module.remember_bitmap_settings({})


def test_svg_options_keep_vector_outline_and_restore_bitmap_mode(tmp_path):
    original = _symbol(tmp_path)
    assert not any(k.startswith("bitmap_") for k in guide_symbol_to_dict(original))
    dialog = guide_replacement_module.GuideBitmapSettingsDialog(
        before_path=str(tmp_path / "lead.svg"), defaults={"zoom_mode": "Fix", "no_decor": True},
    )
    row = dialog.options_row
    assert row.zoom_mode_combo.currentText() == "Zoom"
    assert not row.zoom_mode_combo.isEnabled() and row.zoom_value_edit.isEnabled()
    assert not row.no_decor_check.isEnabled() and not row.after_transparent_check.isEnabled()
    row.zoom_value_edit.setText("125")
    row.offset_x_edit.setText("-12")
    row.offset_y_edit.setText("7")
    symbol = guide_replacement_module.guide_symbol_from_bitmap_dialog(dialog)
    assert symbol == replace(original, bitmap_zoom_percent=125, bitmap_margin_left_px=-12,
                             bitmap_margin_right_px=12, bitmap_margin_bottom_px=-7)
    assert vector_glyph_width(symbol, Style(font_size_px=40)) == 50
    assert vector_glyph_width(replace(symbol, bitmap_margin_right_px=-100), Style(font_size_px=40)) == 0
    dialog.before_edit.setText("before.png")
    assert row.zoom_mode_combo.currentText() == "Fix" and not row.zoom_value_edit.isEnabled()
    assert row.no_decor_check.isEnabled() and row.no_decor_check.isChecked()
    assert row.after_transparent_check.isEnabled()
    dialog.close()


def test_vector_dispatch_follows_svg_suffix(tmp_path):
    assert is_vector_guide_symbol_file(tmp_path / "lead.svg")
    assert is_vector_guide_symbol_file("a.SVG")
    assert not is_vector_guide_symbol_file(tmp_path / "avatar.png")


def test_after_only_bitmap_guide_keeps_visual_and_persists(tmp_path):
    """「走字前图片留空」是合法状态：走字前透明、走字后显示，不能被校验丢掉。"""
    after = _write_png(tmp_path / "after.png", "#00FF00")
    symbol = import_bitmap_guide_symbol(None, after)

    assert guide_symbol_has_visual(symbol)
    assert guide_symbol_is_bitmap(symbol)
    assert guide_symbol_from_dict(guide_symbol_to_dict(symbol)) == symbol


def test_guide_bitmap_settings_keeps_margin_fields_fully_visible(qapp, tmp_path):
    dialog = guide_replacement_module.GuideBitmapSettingsDialog(
        before_path=str(tmp_path / "lead.svg"),
    )
    row = dialog.options_row
    row.offset_x_edit.setText("20")
    row.offset_y_edit.setText("-200")
    original = dialog.settings()
    dialog.show()
    qapp.processEvents()
    for width in (dialog.width(), dialog.minimumWidth()):
        dialog.resize(width, dialog.minimumHeight())
        qapp.processEvents()
        row.advanced_button.click()
        qapp.processEvents()
        assert row.advanced_margins.isVisible()
        assert row.offset_x_edit.geometry().bottom() < row.advanced_margins.y()
        for edit in (
            row.zoom_value_edit, row.offset_x_edit, row.offset_y_edit,
            row.margin_left_px_edit, row.margin_right_px_edit, row.margin_bottom_px_edit,
        ):
            assert edit.visibleRegion().boundingRect().height() == edit.height()
        assert dialog.settings() == original
        row.advanced_button.click()
        qapp.processEvents()
    dialog.close()


def test_guide_bitmap_settings_dialog_requires_at_least_one_image(tmp_path):
    guide_replacement_module.remember_bitmap_settings({})
    before = _write_png(tmp_path / "before.png", "#FF0000")
    dialog = guide_replacement_module.GuideBitmapSettingsDialog()

    assert not dialog.ok_button.isEnabled()
    dialog.before_edit.setText(before)
    assert dialog.ok_button.isEnabled()
    dialog.before_clear_button.click()
    assert not dialog.ok_button.isEnabled()
    dialog.after_edit.setText(str(tmp_path / "after.png"))
    assert dialog.ok_button.isEnabled()
    assert dialog.before_path() == ""
    assert dialog.after_path() == str(tmp_path / "after.png")
    dialog.close()


def test_guide_bitmap_options_row_round_trips_settings():
    row = guide_replacement_module.GuideBitmapOptionsRow(
        defaults={
            "zoom_mode": "Fix",
            "zoom_value": 250,
            "no_decor": True,
            "margin_left_px": 3,
            "margin_right_px": -170,
            "margin_bottom_px": 4,
        }
    )

    assert row.options() == {
        "zoom_mode": "Fix",
        "zoom_value": 250,
        "no_decor": True,
        "after_transparent": False,
        "margin_left_px": 3,
        "margin_right_px": -170,
        "margin_bottom_px": 4,
    }
    assert not row.zoom_value_edit.isEnabled()
    warning = "偏移量过度超出第一个字符可能导致显示异常"
    assert warning in row.margin_left_px_edit.toolTip()
    assert warning in row.margin_right_px_edit.toolTip()
    assert warning in row.margin_bottom_px_edit.toolTip()

    kwargs = guide_replacement_module.bitmap_options_kwargs(row.options())
    assert kwargs == {
        "zoom_percent": 250,
        "fix_size": True,
        "no_decor": True,
        "after_transparent": False,
        "margin_left_px": 3,
        "margin_right_px": -170,
        "margin_bottom_px": 4,
    }

    row.set_options(
        {"zoom_mode": "Zoom", "zoom_value": 80, "no_decor": False,
         "margin_left_px": 0, "margin_right_px": 0, "margin_bottom_px": 0}
    )
    assert guide_replacement_module.bitmap_options_kwargs(row.options())[
        "fix_size"
    ] is False
    assert row.zoom_value_edit.isEnabled()


@pytest.mark.parametrize("left,right,bottom", [(0, 0, 100), (15, 30, -20), (3, -170, 4)])
def test_xy_offsets_preserve_legacy_geometry_and_horizontal_advance(left, right, bottom):
    row = guide_replacement_module.GuideBitmapOptionsRow(defaults={
        "margin_left_px": left, "margin_right_px": right, "margin_bottom_px": bottom,
    })
    assert row.offset_x_edit.text() == str(left)
    assert row.offset_y_edit.text() == str(-bottom)
    assert row.options()["margin_right_px"] == right
    assert row.advanced_margins.isHidden()
    row.offset_x_edit.setText("25")
    row.offset_y_edit.setText("-40")
    options = row.options()
    assert options["margin_left_px"] == 25
    assert options["margin_left_px"] + options["margin_right_px"] == left + right
    assert options["margin_bottom_px"] == 40
    row.advanced_button.click()
    assert not row.advanced_margins.isHidden()
    row.margin_right_px_edit.setText("50")
    row.margin_bottom_px_edit.setText("-10")
    assert row.offset_y_edit.text() == "10"
    row.offset_x_edit.setText("30")
    assert row.options()["margin_right_px"] == 45  # Preserve the advanced 25+50 total.
    before = row.options()
    row.offset_x_edit.setText("-")
    assert row.options() == before
    row.close()


def test_guide_bitmap_settings_dialog_prefills_from_session_memory(tmp_path):
    before = _write_png(tmp_path / "mem.png", "#FF0000")
    guide_replacement_module.remember_bitmap_settings(
        {
            "before_path": before,
            "after_path": "",
            "zoom_mode": "Zoom",
            "zoom_value": 90,
            "no_decor": True,
            "margin_left_px": 0,
            "margin_right_px": -20,
            "margin_bottom_px": 0,
        }
    )
    try:
        dialog = guide_replacement_module.GuideBitmapSettingsDialog()

        assert dialog.before_path() == before
        assert dialog.after_path() == ""
        assert dialog.ok_button.isEnabled()
        assert dialog.options_row.zoom_value_edit.text() == "90"
        assert dialog.options_row.no_decor_check.isChecked()
        assert dialog.options_row.margin_right_px_edit.text() == "-20"
        dialog.close()
    finally:
        guide_replacement_module.remember_bitmap_settings({})


def test_bitmap_dialog_apply_keeps_batch_detection_memory(tmp_path):
    """图片导唱符设置只覆盖图片与选项键，批量对话框的检测条件记忆不能被抹掉。"""
    before = _write_png(tmp_path / "before.png", "#FF0000")
    guide_replacement_module.remember_bitmap_settings(
        {"marker": "「", "non_prefix": True}
    )
    try:
        dialog = guide_replacement_module.GuideBitmapSettingsDialog()
        dialog.before_edit.setText(str(before))

        symbol = guide_replacement_module.guide_symbol_from_bitmap_dialog(dialog)

        assert symbol is not None
        remembered = guide_replacement_module.last_bitmap_settings()
        assert remembered["before_path"] == str(before)
        assert remembered["marker"] == "「"
        assert remembered["non_prefix"] is True
    finally:
        guide_replacement_module.remember_bitmap_settings({})


def test_bitmap_guide_import_applies_emoji_style_options(tmp_path):
    before = _write_png(tmp_path / "before.png", "#FF0000")
    after = _write_png(tmp_path / "after.png", "#0000FF")

    symbol = import_bitmap_guide_symbol(
        before,
        after,
        zoom_percent=40,
        fix_size=True,
        no_decor=True,
        margin_left_px=1,
        margin_right_px=-170,
        margin_bottom_px=2,
    )

    assert symbol.bitmap_zoom_percent == 40
    assert symbol.bitmap_fix_size is True
    assert symbol.bitmap_no_decor is True
    assert (symbol.bitmap_margin_left_px, symbol.bitmap_margin_right_px,
            symbol.bitmap_margin_bottom_px) == (1, -170, 2)
    assert guide_symbol_from_dict(guide_symbol_to_dict(symbol)) == symbol


def _avatar_alpha_and_bounds(image: QImage, *, blue=False):
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    data = bytes(rgba.constBits().asstring(rgba.sizeInBytes()))
    pixels = [
        i for i in range(0, len(data), 4)
        if data[i + 3] > 0 and data[i + (2 if blue else 0)] > 240
        and data[i + 1] < 16 and data[i + (0 if blue else 2)] < 16
    ]
    if not pixels:
        return 0, None
    xs = [i // 4 % image.width() for i in pixels]
    ys = [i // 4 // image.width() for i in pixels]
    return max(data[i + 3] for i in pixels), (min(xs), min(ys), max(xs), max(ys))


def _count_color_pixels(image: QImage, color: str) -> int:
    target = QColor(color)
    count = 0
    for y in range(image.height()):
        for x in range(image.width()):
            pixel = image.pixelColor(x, y)
            if pixel.alpha() <= 0:
                continue
            if all(
                abs(getattr(pixel, channel)() - getattr(target, channel)())
                <= 24
                for channel in ("red", "green", "blue")
            ):
                count += 1
    return count


def _count_magenta_halo_pixels(image: QImage) -> int:
    """半透明光晕与深色背景合成后不再是纯色，按「红蓝同强、绿弱」判晕。"""
    count = 0
    for y in range(image.height()):
        for x in range(image.width()):
            pixel = image.pixelColor(x, y)
            red, green, blue = pixel.red(), pixel.green(), pixel.blue()
            if red > 90 and blue > 60 and red > green + 50 and blue > green + 30:
                count += 1
    return count


def _transparent_png(path, size: int = 8) -> None:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(0, 0, 0, 0))
    assert image.save(str(path))


def _red_png(path, size: int = 64) -> None:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(255, 0, 0, 255))
    assert image.save(str(path))


def test_bitmap_inline_avatar_content_size_prefers_after_image(tmp_path):
    """窄长透明占位 before 图 + 真图 after：格子尺寸按 after 图计算。

    旧实现按 before 图定宽高比，2×400 的透明占位会把头像格子压成
    像素级细条——after 图被挤进 1px 宽的竖线里，表现为「一条细线」。
    """
    narrow = QImage(2, 400, QImage.Format.Format_ARGB32_Premultiplied)
    narrow.fill(QColor(0, 0, 0, 0))
    assert narrow.save(str(tmp_path / "spacer.png"))
    square = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
    square.fill(QColor(255, 0, 0, 255))
    assert square.save(str(tmp_path / "avatar.png"))
    symbol = GuideSymbol(
        name="avatar",
        kind="bitmap",
        bitmap_before_path=str(tmp_path / "spacer.png"),
        bitmap_after_path=str(tmp_path / "avatar.png"),
        bitmap_no_decor=True,
    )
    style = Style(font_family="Arial", font_size_px=64)

    assert vector_glyph_width(symbol, style) == 64

    # 无 after 图的符号（分色 1x1 占位）仍按 before 图定尺寸。
    before_only = replace(symbol, bitmap_after_path=None)
    spacer_square = QImage(1, 1, QImage.Format.Format_ARGB32_Premultiplied)
    spacer_square.fill(QColor(0, 0, 0, 0))
    assert spacer_square.save(str(tmp_path / "sq.png"))
    before_only = replace(before_only, bitmap_before_path=str(tmp_path / "sq.png"))
    assert vector_glyph_width(before_only, style) == 64


def test_detects_one_or_more_consecutive_timed_prefix_markers():
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("h", 1000), TimingChar("歌", 2000)],
                end_ms=2500,
            ),
            TimingLine(
                chars=[
                    TimingChar("h", 3000),
                    TimingChar("h", 3400),
                    TimingChar("詞", 4100),
                ],
                end_ms=4500,
            ),
            TimingLine(
                chars=[TimingChar("t", 5000), TimingChar("est", 5300)],
                end_ms=5800,
            ),
        ]
    )

    matches = detect_guide_prefix_matches(track, "h")

    assert [match.row for match in matches] == [0, 1]
    assert [match.prefix for match in matches] == [("h",), ("h", "h")]
    assert [match.intervals_ms for match in matches] == [(1000,), (400, 700)]
    assert guide_marker_options(track)[0] == ("h", 2)


def test_detection_can_include_consecutive_markers_inside_a_line():
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", 1000),
                    TimingChar("h", 1500),
                    TimingChar("h", 1800),
                    TimingChar("詞", 2300),
                    TimingChar("h", 2800),
                ],
                end_ms=3200,
            )
        ]
    )

    assert detect_guide_prefix_matches(track, "h") == []
    matches = detect_guide_prefix_matches(
        track, "h", include_non_prefix=True
    )

    assert [match.start_index for match in matches] == [1, 4]
    assert [match.count for match in matches] == [2, 1]
    assert [match.replacement_text for match in matches] == [
        "歌◆◆詞h",
        "歌hh詞◆",
    ]
    assert matches[0].intervals_ms == (300, 500)
    assert matches[1].intervals_ms == (400,)


def test_existing_prefix_guide_can_be_replaced_again(tmp_path):
    line = TimingLine(
        chars=[
            TimingChar("h", 1000, role_label="导唱"),
            TimingChar("歌", 2000),
        ],
        end_ms=2500,
    )
    old_symbol = replace(
        _symbol(tmp_path),
        name="old",
        replacement_prefix=("h",),
        role_labels=("导唱",),
    )
    line.guide_symbol = old_symbol
    match = detect_guide_prefix_matches(TimingTrack(lines=[line]), "h")[0]

    replacement = replacement_symbol_for_match(
        replace(_symbol(tmp_path), name="new"),
        line,
        match,
    )

    assert match.has_guide_symbol
    assert replacement is not None
    assert replacement.name == "new"
    assert guide_symbol_role_labels(replacement) == ("导唱",)


def test_multiple_guides_keep_independent_role_labels_in_project(tmp_path):
    symbol = guide_symbol_with_role_labels(
        _symbol(tmp_path, count=3), ["角色A", "角色B", None]
    )

    restored = guide_symbol_from_dict(guide_symbol_to_dict(symbol))

    assert restored == symbol
    assert guide_symbol_role_labels(restored) == ("角色A", "角色B", None)
    assert TimingTrack(
        lines=[TimingLine(chars=[TimingChar("歌", 5000)], guide_symbol=restored)]
    ).role_options == ["角色A", "角色B"]


def test_legacy_guide_symbol_payload_defaults_to_one_glyph(tmp_path):
    legacy = guide_symbol_to_dict(_symbol(tmp_path))
    assert legacy is not None
    legacy.pop("count")
    legacy.pop("role_labels")
    legacy["role_label"] = "角色A"

    restored = guide_symbol_from_dict(legacy)

    assert restored is not None
    assert restored.count == 1
    assert guide_symbol_role_labels(restored) == ("角色A",)


def test_char_role_dialog_exposes_guide_as_first_selectable_character(tmp_path):
    symbol = _symbol(tmp_path)
    dialog = _CharRoleDialog(
        0,
        ["导", "歌"],
        ["导唱", None],
        ["导唱"],
        Style(),
        vector_symbols=[symbol, None],
    )

    assert dialog.char_labels() == ["导唱", None]
    assert dialog._chips.role_tooltip_text(0) == "导唱符 · 角色方案：导唱"
    dialog.close()


def _fake_bitmap_settings_dialog(
    monkeypatch, module, *, before="", after="", options=None
):
    """把模块里的图片导唱符设置对话框换成一个已确认的假对话框。"""

    class _SettingsDialog:
        def __init__(self, *, start_dir: str = "", parent=None) -> None:
            pass

        def exec(self) -> int:
            return QDialog.DialogCode.Accepted.value

        def deleteLater(self) -> None:
            pass

        def before_path(self) -> str:
            return before

        def after_path(self) -> str:
            return after

        def options(self) -> dict:
            return dict(options or {})

        def settings(self) -> dict:
            return {
                "before_path": before,
                "after_path": after,
                **(options or {}),
            }

    monkeypatch.setattr(module, "GuideBitmapSettingsDialog", _SettingsDialog)
    return _SettingsDialog


def test_char_role_dialog_replaces_only_selected_source_chars_with_svg(
    tmp_path, monkeypatch
):
    prefix_symbol = _symbol(tmp_path)
    replacement_path = tmp_path / "replacement.svg"
    replacement_path.write_text(
        '<svg viewBox="0 0 20 20"><path d="M2 2 L18 10 L2 18 Z"/></svg>',
        encoding="utf-8",
    )
    _fake_bitmap_settings_dialog(
        monkeypatch,
        lyrics_list_module,
        before=str(replacement_path),
        options={"zoom_value": 120, "margin_left_px": 4, "margin_right_px": -10, "margin_bottom_px": 6},
    )
    dialog = _CharRoleDialog(
        0,
        ["导", "歌", "詞"],
        [None, None, None],
        [],
        Style(),
        vector_symbols=[prefix_symbol, None, None],
        protected_prefix_count=1,
    )
    dialog._chips._selected = {0, 2}
    dialog._chips.selectionChanged.emit()

    dialog._replace_selected_with_symbol()

    symbols = dialog.char_vector_symbols()
    assert symbols[0] == prefix_symbol
    assert symbols[1] is None
    assert symbols[2] is not None
    assert symbols[2].name == "replacement"
    assert symbols[2].kind == "vector"
    assert (symbols[2].bitmap_zoom_percent, symbols[2].bitmap_margin_left_px,
            symbols[2].bitmap_margin_right_px, symbols[2].bitmap_margin_bottom_px) == (120, 4, -10, 6)
    dialog.close()


def test_char_role_dialog_replaces_selected_chars_with_bitmap_image(
    tmp_path, monkeypatch
):
    """走字前/后图片由用户在设置对话框里自选槽位，选项随符号写入。"""
    before = _write_png(tmp_path / "before.png", "#FF0000")
    after = _write_png(tmp_path / "after.png", "#0000FF")
    _fake_bitmap_settings_dialog(
        monkeypatch,
        lyrics_list_module,
        before=before,
        after=after,
        options={
            "zoom_mode": "Zoom",
            "zoom_value": 130,
            "no_decor": True,
            "margin_left_px": 2,
            "margin_right_px": -170,
            "margin_bottom_px": 0,
        },
    )
    dialog = _CharRoleDialog(
        0,
        ["歌", "詞"],
        [None, None],
        [],
        Style(),
        vector_symbols=[None, None],
    )
    dialog._chips._selected = {1}
    dialog._chips.selectionChanged.emit()

    dialog._replace_selected_with_symbol()

    symbols = dialog.char_vector_symbols()
    assert symbols[0] is None
    assert symbols[1] is not None
    assert symbols[1].kind == "bitmap"
    assert symbols[1].bitmap_before_path == before
    assert symbols[1].bitmap_after_path == after
    assert symbols[1].name == "before"
    assert symbols[1].bitmap_zoom_percent == 130
    assert symbols[1].bitmap_no_decor is True
    assert symbols[1].bitmap_margin_left_px == 2
    assert symbols[1].bitmap_margin_right_px == -170
    dialog.close()


def test_char_role_dialog_after_only_bitmap_replacement(tmp_path, monkeypatch):
    """走字前留空是合法用法：只有走字后图片也能替换（走字前透明）。"""
    after = _write_png(tmp_path / "after.png", "#0000FF")
    _fake_bitmap_settings_dialog(
        monkeypatch,
        lyrics_list_module,
        after=after,
    )
    dialog = _CharRoleDialog(
        0,
        ["歌"],
        [None],
        [],
        Style(),
        vector_symbols=[None],
    )
    dialog._chips._selected = {0}
    dialog._chips.selectionChanged.emit()

    dialog._replace_selected_with_symbol()

    symbols = dialog.char_vector_symbols()
    assert symbols[0] is not None
    assert symbols[0].kind == "bitmap"
    assert symbols[0].bitmap_before_path is None
    assert symbols[0].bitmap_after_path == after
    dialog.close()


def test_char_role_dialog_bitmap_replacement_cancel_keeps_chars(
    tmp_path, monkeypatch
):
    """图片导唱符设置取消时不应替换任何字符。"""

    class _CancelledSettingsDialog:
        def __init__(self, *, start_dir: str = "", parent=None) -> None:
            pass

        def exec(self) -> int:
            return QDialog.DialogCode.Rejected.value

        def deleteLater(self) -> None:
            pass

    monkeypatch.setattr(
        lyrics_list_module, "GuideBitmapSettingsDialog", _CancelledSettingsDialog
    )
    dialog = _CharRoleDialog(
        0,
        ["歌", "詞"],
        [None, None],
        [],
        Style(),
        vector_symbols=[None, None],
    )
    dialog._chips._selected = {1}
    dialog._chips.selectionChanged.emit()

    dialog._replace_selected_with_symbol()

    assert dialog.char_vector_symbols() == [None, None]
    dialog.close()


def test_char_role_dialog_enables_replacement_on_unprotected_chips(tmp_path):
    """保护前缀为 0（行首标记替换模式）时，第 0 个芯片也能替换/还原。"""
    symbol = _symbol(tmp_path)
    dialog = _CharRoleDialog(
        0,
        ["h", "歌"],
        [None, None],
        [],
        Style(),
        vector_symbols=[symbol, None],
        protected_prefix_count=0,
    )

    dialog._chips._selected = {0}
    dialog._chips.selectionChanged.emit()

    assert dialog._replace_symbol_button.isEnabled()
    assert dialog._restore_symbol_button.isEnabled()
    dialog.close()


def test_char_role_dialog_opens_prefix_replacement_without_protection(
    tmp_path, monkeypatch
):
    """行首标记替换的行：芯片并入正文序列（原字符文本可见），不再是保护前缀。

    批量识别替换后双击进入逐字符角色，「替换为图片导唱符」「还原导唱符为
    原字符」必须对被替换的标记芯片可用。
    """
    before = _write_png(tmp_path / "avatar.png", "#FF0000")
    guide = GuideSymbol(
        kind="bitmap",
        bitmap_before_path=before,
        count=2,
        replacement_prefix=("h", "h"),
        role_labels=(None, None),
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("h", 1000),
                    TimingChar("h", 1200),
                    TimingChar("歌", 1500),
                ],
                end_ms=2000,
                guide_symbol=guide,
            )
        ]
    )
    captured: dict[str, object] = {}

    class CapturingDialog:
        def __init__(self, row, texts, labels, role_options, style, parent, **kwargs):
            captured.update(kwargs)
            captured["texts"] = list(texts)

        def exec(self):
            return QDialog.DialogCode.Rejected

        def deleteLater(self) -> None:
            pass

    monkeypatch.setattr(lyrics_list_module, "_CharRoleDialog", CapturingDialog)
    panel = LyricsPanel()
    panel.set_track(track)
    panel._edit_char_roles(0)
    panel.close()

    assert captured["texts"] == ["h", "h", "歌"]
    assert captured["protected_prefix_count"] == 0
    vector_symbols = captured["vector_symbols"]
    assert vector_symbols == [guide, guide, None]


def _prefix_replacement_window(tmp_path, monkeypatch, guide):
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("h", 1000),
                    TimingChar("h", 1200),
                    TimingChar("歌", 1500),
                ],
                end_ms=2000,
                guide_symbol=guide,
            )
        ]
    )
    monkeypatch.setattr(
        main_window_module.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    monkeypatch.setenv(
        "KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings")
    )
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    return window, track


def test_prefix_chip_edits_convert_guide_to_inline_replacements(tmp_path, monkeypatch):
    """全序列逐字编辑：任一前缀芯片被还原/替换时拆成行内替换，视觉不变。"""
    before = _write_png(tmp_path / "avatar.png", "#FF0000")
    guide = GuideSymbol(
        kind="bitmap",
        bitmap_before_path=before,
        count=2,
        replacement_prefix=("h", "h"),
        role_labels=(None, None),
    )
    replacement = GuideSymbol(
        kind="bitmap",
        bitmap_before_path=before,
        bitmap_no_decor=True,
    )
    window, track = _prefix_replacement_window(tmp_path, monkeypatch, guide)
    line = track.lines[0]

    # 第二个芯片还原为原字符，第一个芯片换成新符号
    window._on_inline_char_edit_changed(
        0, None, [None, None, None], [replacement, None, None]
    )

    assert line.guide_symbol is None
    assert line.inline_guide_symbols == {0: replacement}
    assert "".join(ch.text for ch in line.chars) == "hh歌"
    window.close()


def test_prefix_chip_edits_keep_guide_when_all_chips_unchanged(tmp_path, monkeypatch):
    """全部前缀芯片未改动时保留行级导唱符（仅角色随标签更新）。"""
    before = _write_png(tmp_path / "avatar.png", "#FF0000")
    guide = GuideSymbol(
        kind="bitmap",
        bitmap_before_path=before,
        count=2,
        replacement_prefix=("h", "h"),
        role_labels=(None, None),
    )
    window, track = _prefix_replacement_window(tmp_path, monkeypatch, guide)
    line = track.lines[0]

    window._on_inline_char_edit_changed(
        0, None, ["导唱", "导唱", None], [guide, guide, None]
    )

    assert line.guide_symbol is not None
    assert line.guide_symbol.replacement_prefix == ("h", "h")
    assert guide_symbol_role_labels(line.guide_symbol) == ("导唱", "导唱")
    assert line.inline_guide_symbols == {}
    window.close()


def test_char_role_dialog_restores_selected_svg_replacements_only(tmp_path):
    prefix_symbol = _symbol(tmp_path)
    first_symbol = replace(_symbol(tmp_path), name="first")
    second_symbol = replace(_symbol(tmp_path), name="second")
    dialog = _CharRoleDialog(
        0,
        ["导", "歌", "詞", "音"],
        [None, None, None, None],
        [],
        Style(),
        vector_symbols=[prefix_symbol, first_symbol, second_symbol, None],
        protected_prefix_count=1,
    )

    assert not dialog._restore_symbol_button.isEnabled()

    dialog._chips._selected = {0}
    dialog._chips.selectionChanged.emit()
    assert not dialog._restore_symbol_button.isEnabled()

    dialog._chips._selected = {1, 3}
    dialog._chips.selectionChanged.emit()
    assert dialog._restore_symbol_button.isEnabled()
    dialog._restore_selected_symbol()

    symbols = dialog.char_vector_symbols()
    assert symbols[0] == prefix_symbol
    assert symbols[1] is None
    assert symbols[2] == second_symbol
    assert symbols[3] is None
    assert not dialog._restore_symbol_button.isEnabled()
    dialog.close()


def test_guide_symbol_settings_dialog_returns_count_and_interval():
    dialog = _GuideSymbolSettingsDialog(count=3, interval_ms=750)

    assert dialog.windowTitle() == "导唱符设置"
    assert dialog.settings() == (3, 750)
    dialog.close()


def test_prefix_replace_dialog_lists_candidates_and_keeps_ambiguous_rows_selectable(
    tmp_path,
):
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)]),
            TimingLine(chars=[TimingChar("h", 3000), TimingChar("詞", 4100)]),
        ]
    )
    dialog = GuidePrefixReplaceDialog(track)
    dialog.set_before_path(tmp_path / "lead.svg")

    assert dialog.windowTitle() == "批量识别导唱标记"
    assert dialog.non_prefix_check.text() == "允许搜索非行首字符"
    assert dialog.marker_edit.width() == 105
    assert "2 行" in dialog.summary_label.text()
    assert [match.row for match in dialog.selected_matches()] == [0, 1]
    dialog._row_checks[1].setCheckState(Qt.CheckState.Unchecked)
    assert [match.row for match in dialog.selected_matches()] == [0]
    dialog.close()


def test_existing_guide_candidate_checkbox_and_batch_role_button_are_available(
    tmp_path,
):
    symbol = replace(
        _symbol(tmp_path),
        replacement_prefix=("h",),
    )
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("h", 1000), TimingChar("歌", 2000)],
                guide_symbol=symbol,
            )
        ]
    )
    dialog = GuidePrefixReplaceDialog(track, role_options=["角色A", "角色B"])

    check_item = dialog._row_checks[0]
    assert check_item.flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert check_item.checkState() == Qt.CheckState.Unchecked
    assert "可重新替换" in dialog.table.item(0, 6).text()
    assert "可替换 1 处" in dialog.summary_label.text()
    assert not dialog.batch_role_button.isEnabled()

    check_item.setCheckState(Qt.CheckState.Checked)
    QApplication.processEvents()

    assert dialog.selected_matches() == [dialog._matches[0]]
    assert dialog.batch_role_button.isEnabled()
    assert not dialog.ok_button.isEnabled()
    dialog.set_before_path(tmp_path / "lead.svg")
    assert dialog.ok_button.isEnabled()
    dialog.close()


def test_prefix_replace_dialog_accepts_after_only_image_symbol(tmp_path):
    """走字前可留空：只填走字后图片也应满足应用条件（走字前透明）。"""
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])]
    )
    dialog = GuidePrefixReplaceDialog(track)

    assert dialog.before_path() is None
    assert dialog.after_path() is None
    assert not dialog.ok_button.isEnabled()

    after = tmp_path / "after.png"
    dialog.set_after_path(after)
    assert dialog.after_path() == after
    assert dialog.ok_button.isEnabled()

    dialog.after_clear_button.click()
    assert not dialog.ok_button.isEnabled()

    dialog.set_before_path(tmp_path / "before.png")
    assert dialog.ok_button.isEnabled()

    dialog.before_clear_button.click()
    dialog.after_edit.setText(str(after))
    assert dialog.ok_button.isEnabled()
    assert dialog.bitmap_options()["zoom_mode"] == "Zoom"
    dialog.close()


def test_batch_role_button_does_not_require_svg_or_cached_role_options():
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])]
    )
    dialog = GuidePrefixReplaceDialog(track)

    assert dialog.selected_matches()
    assert dialog.before_path() is None
    assert dialog.after_path() is None
    assert dialog.batch_role_button.isEnabled()
    assert not dialog.ok_button.isEnabled()
    dialog.close()


def test_track_role_assignment_returns_plain_role_history_values():
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("甲", 1000), TimingChar("乙", 1500)]),
            TimingLine(chars=[], is_blank=True),
        ]
    )

    assignment = assign_role_to_track_rows(track, [1, 0, 0, 99], " 主唱 ")

    assert assignment is not None
    assert assignment.role_label == "主唱"
    assert assignment.rows == (0,)
    assert assignment.old_values == ((None, None),)
    assert assignment.new_values == (("主唱", "主唱"),)
    assert assignment.includes_guide_symbols is False
    assert [char.role_label for char in track.lines[0].chars] == ["主唱", "主唱"]


def test_track_role_assignment_updates_guide_and_character_roles_together():
    symbol = GuideSymbol(count=2)
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("甲", 1000)], guide_symbol=symbol)]
    )

    assignment = assign_role_to_track_rows(track, [0], "和声")

    assert assignment is not None
    assert assignment.includes_guide_symbols is True
    assert assignment.old_values == ((symbol, (None,)),)
    updated_symbol, updated_labels = assignment.new_values[0]
    assert updated_symbol.role_labels == ("和声", "和声")
    assert updated_labels == ("和声",)
    assert track.lines[0].guide_symbol == updated_symbol
    assert track.lines[0].chars[0].role_label == "和声"


def test_track_role_options_include_inline_guide_symbol_roles():
    """只挂在行内导唱符上的角色也算「出现过」，与改名 / 删除的改写覆盖面一致。"""
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("甲", 1000), TimingChar("乙", 1500)],
                guide_symbol=GuideSymbol(count=1, role_labels=("行前",)),
                inline_guide_symbols={
                    1: GuideSymbol(count=1, role_labels=("行内",)),
                },
            )
        ]
    )
    track.lines[0].chars[0].role_label = "正文"

    assert track.role_options == ["行前", "行内", "正文"]


def test_batch_role_button_reads_project_roles_when_clicked(monkeypatch):
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])]
    )
    roles: list[str] = []
    dialog = GuidePrefixReplaceDialog(
        track,
        role_options_provider=lambda: list(roles),
    )
    received: list[tuple[list, str]] = []
    observed_options: list[list[str]] = []
    dialog.roleSchemeApplyRequested.connect(
        lambda matches, role: received.append((matches, role))
    )
    monkeypatch.setattr(
        guide_replacement_module,
        "choose_guide_role_scheme",
        lambda options, **_kwargs: observed_options.append(options)
        or (options[0] if options else None),
    )

    roles.append("稍后创建的角色")
    dialog.batch_role_button.click()

    assert observed_options == [["稍后创建的角色"]]
    assert received == [(dialog.selected_matches(), "稍后创建的角色")]
    dialog.close()


def test_empty_role_scheme_choice_still_opens_dialog(monkeypatch):
    opened: list[list[str]] = []

    class RejectedDialog:
        def __init__(self, role_names, **_kwargs):
            opened.append(role_names)

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(
        guide_replacement_module, "GuideRoleSchemeDialog", RejectedDialog
    )

    assert (
        guide_replacement_module.choose_guide_role_scheme(
            [],
            prompt="请选择角色方案。",
        )
        is None
    )
    assert opened == [[]]


def test_guide_role_scheme_dialog_uses_existing_project_roles():
    dialog = GuideRoleSchemeDialog(
        ["角色A", "角色B"],
        prompt="请选择角色方案。",
    )

    assert dialog.windowTitle() == "批量应用角色方案"
    assert dialog.role_combo.count() == 2
    assert dialog.role_name() == "角色A"
    dialog.role_combo.setCurrentIndex(1)
    assert dialog.role_name() == "角色B"
    dialog.close()


@pytest.mark.parametrize("accepted", [False, True])
@pytest.mark.parametrize("checked", [False, True])
def test_automatic_role_prompt_defaults_checked_and_remembers_both_choices(monkeypatch, accepted, checked):
    choices = []
    def choose(dialog):
        assert dialog.do_not_prompt_check.text() == "本次项目不再提示"
        assert not dialog.do_not_prompt_check.isHidden()
        assert dialog.do_not_prompt_check.isChecked()
        dialog.do_not_prompt_check.setChecked(checked)
        return QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected
    monkeypatch.setattr(GuideRoleSchemeDialog, "exec", choose)
    role = guide_replacement_module.choose_guide_role_scheme(
        ["角色A"], prompt="是否应用角色方案？", on_do_not_prompt=choices.append,
    )
    assert role == ("角色A" if accepted else None)
    assert choices == [checked]


def test_manual_role_dialog_does_not_offer_prompt_suppression():
    dialog = GuideRoleSchemeDialog(["角色A"], prompt="请选择角色方案。")
    assert dialog.do_not_prompt_check.isHidden()
    dialog.close()


def test_batch_role_button_emits_checked_matches_from_shared_role_dialog(
    monkeypatch,
):
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])]
    )
    dialog = GuidePrefixReplaceDialog(track, role_options=["角色A", "角色B"])
    received: list[tuple[list, str]] = []
    dialog.roleSchemeApplyRequested.connect(
        lambda matches, role: received.append((matches, role))
    )
    monkeypatch.setattr(
        guide_replacement_module,
        "choose_guide_role_scheme",
        lambda roles, **_kwargs: "角色B" if roles == ["角色A", "角色B"] else None,
    )

    dialog.batch_role_button.click()

    assert len(received) == 1
    assert received[0][0] == dialog.selected_matches()
    assert received[0][1] == "角色B"
    dialog.close()


def test_marker_enter_only_refreshes_results_and_table_has_no_row_selection(
    monkeypatch,
):
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])]
    )
    browse_calls = 0

    def browse(*_args, **_kwargs):
        nonlocal browse_calls
        browse_calls += 1
        return "", ""

    monkeypatch.setattr(
        guide_replacement_module.QFileDialog, "getOpenFileName", browse
    )
    dialog = GuidePrefixReplaceDialog(track)
    dialog.show()
    QApplication.processEvents()
    dialog.marker_edit.setText("t")
    dialog.marker_edit.setFocus()

    QTest.keyClick(dialog.marker_edit, Qt.Key.Key_Return)
    QApplication.processEvents()

    assert browse_calls == 0
    assert "0 行" in dialog.summary_label.text()
    assert dialog.table.selectionMode() == QAbstractItemView.SelectionMode.NoSelection
    assert not dialog.table.selectedItems()
    dialog.close()


def test_dialog_checkbox_enables_non_prefix_detection():
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", 1000),
                    TimingChar("h", 1500),
                    TimingChar("詞", 2000),
                ],
                end_ms=2500,
            )
        ]
    )
    dialog = GuidePrefixReplaceDialog(track)
    dialog.marker_edit.setText("h")
    dialog.refresh_matches()
    assert dialog.table.rowCount() == 0

    dialog.non_prefix_check.setChecked(True)
    QApplication.processEvents()

    assert dialog.table.rowCount() == 1
    assert dialog.selected_matches()[0].start_index == 1
    assert "1 处" in dialog.summary_label.text()
    dialog.close()


def test_prefix_replace_dialog_prefills_last_batch_settings(tmp_path):
    """上次确认过的整套设置（图片/选项/标记/非行首）在下次打开时预填。"""
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)]),
            TimingLine(chars=[TimingChar("h", 3000), TimingChar("詞", 4100)]),
        ]
    )
    guide_replacement_module.remember_bitmap_settings(
        {
            "before_path": "D:/lead.svg",
            "after_path": "D:/after.png",
            "zoom_mode": "Fix",
            "zoom_value": 250,
            "no_decor": True,
            "margin_left_px": 3,
            "margin_right_px": -170,
            "margin_bottom_px": 4,
            "marker": "h",
            "non_prefix": True,
        }
    )
    try:
        dialog = GuidePrefixReplaceDialog(track)

        assert dialog.before_edit.text() == "D:/lead.svg"
        assert dialog.after_edit.text() == "D:/after.png"
        # An after image is chosen, so「走字后透明」has nothing to clear.
        assert not dialog.options_row.after_transparent_check.isEnabled()
        assert dialog.bitmap_options() == {
            "zoom_mode": "Fix",
            "zoom_value": 250,
            "no_decor": True,
            "after_transparent": False,
            "margin_left_px": 3,
            "margin_right_px": -170,
            "margin_bottom_px": 4,
        }
        assert dialog.non_prefix_check.isChecked()
        assert dialog.marker_edit.text() == "h"
        assert "2 处" in dialog.summary_label.text()
        dialog.close()
    finally:
        guide_replacement_module.remember_bitmap_settings({})


def test_prefix_replace_dialog_keeps_unlisted_marker_from_memory():
    """记忆的标记字符不在候选里时直接回填输入框并按它检测。"""
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("あ", 1000), TimingChar("い", 2000)])]
    )
    guide_replacement_module.remember_bitmap_settings({"marker": "ｘ"})
    try:
        dialog = GuidePrefixReplaceDialog(track)

        assert dialog.candidate_combo.count() == 0
        assert dialog.marker_edit.text() == "ｘ"
        assert "0 处" in dialog.summary_label.text()
        dialog.close()
    finally:
        guide_replacement_module.remember_bitmap_settings({})


def test_prefix_replace_dialog_accept_remembers_full_batch_settings():
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])]
    )
    guide_replacement_module.remember_bitmap_settings({})
    try:
        dialog = GuidePrefixReplaceDialog(track)
        dialog.set_before_path("D:/lead.svg")
        dialog.after_edit.setText(" D:/after.png ")
        dialog.marker_edit.setText(" h ")
        dialog.non_prefix_check.setChecked(True)

        dialog.done(QDialog.DialogCode.Rejected)
        assert guide_replacement_module.last_bitmap_settings() == {}

        dialog.done(QDialog.DialogCode.Accepted)
        remembered = guide_replacement_module.last_bitmap_settings()
        # before_path() 过一道 Path，Windows 下分隔符归一成反斜杠。
        assert remembered["before_path"] == "D:\\lead.svg"
        assert remembered["after_path"] == "D:\\after.png"
        assert remembered["marker"] == "h"
        assert remembered["non_prefix"] is True
        assert remembered["zoom_mode"] == "Zoom"
        assert remembered["zoom_value"] == 100
        dialog.close()
    finally:
        guide_replacement_module.remember_bitmap_settings({})


def test_lyrics_preview_shows_embedded_guide_icon(tmp_path):
    symbol = _symbol(tmp_path)
    panel = LyricsPanel()
    panel.set_track(
        TimingTrack(
            lines=[
                TimingLine(
                    chars=[TimingChar("歌", 2000)],
                    end_ms=2500,
                    guide_symbol=symbol,
                )
            ]
        )
    )

    item = panel.table_widget.item(0, COL_CONTENT)
    assert item is not None
    assert not item.icon().isNull()
    assert "行前导唱符" in item.toolTip()
    panel.close()


def test_direct_guide_import_refreshes_lyrics_and_preview_immediately(
    tmp_path, monkeypatch
):
    svg_path = tmp_path / "lead.svg"
    _symbol(tmp_path)
    track = TimingTrack(
        lines=[TimingLine(chars=[TimingChar("歌", 1000)], end_ms=2000)]
    )

    class AcceptedSettingsDialog:
        def __init__(self, *_args, **_kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def settings(self):
            return 1, 1000

    class AcceptedBitmapDialog:
        def __init__(self, *_args, **_kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def before_path(self):
            return str(svg_path)

        def after_path(self):
            return ""

        def options(self):
            return {}

        def settings(self):
            return {"before_path": str(svg_path), "after_path": ""}

    monkeypatch.setattr(
        main_window_module, "GuideBitmapSettingsDialog", AcceptedBitmapDialog
    )
    monkeypatch.setattr(
        main_window_module, "_GuideSymbolSettingsDialog", AcceptedSettingsDialog
    )
    monkeypatch.setattr(
        main_window_module.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    monkeypatch.setenv(
        "KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings")
    )
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    window._lyrics_panel.set_track(track)
    preview_tracks = []
    monkeypatch.setattr(window._preview_panel, "set_track", preview_tracks.append)

    window._on_guide_symbol_import_requested([0])

    item = window._lyrics_panel.table_widget.item(0, COL_CONTENT)
    assert track.lines[0].guide_symbol is not None
    assert item is not None
    assert not item.icon().isNull()
    assert preview_tracks == [track]
    window.close()


def test_lyrics_preview_hides_replaced_prefix_and_preserves_source_chars(tmp_path):
    symbol = replace(
        _symbol(tmp_path), count=1, replacement_prefix=("h",), role_labels=(None,)
    )
    line = TimingLine(
        chars=[TimingChar("h", 1000), TimingChar("歌词", 2000)],
        end_ms=2500,
        guide_symbol=symbol,
    )
    panel = LyricsPanel()
    panel.set_track(TimingTrack(lines=[line]))

    item = panel.table_widget.item(0, COL_CONTENT)
    assert item is not None
    assert item.text() == "歌词"
    assert "行首标记替换" in item.toolTip()
    assert "".join(char.text for char in line.chars) == "h歌词"
    panel.close()


def test_lyrics_preview_marks_inline_svg_without_changing_source_text(tmp_path):
    symbol = _symbol(tmp_path)
    line = TimingLine(
        chars=[TimingChar("歌", 1000), TimingChar("h", 1500), TimingChar("詞", 2000)],
        end_ms=2500,
        inline_guide_symbols={1: symbol},
    )
    panel = LyricsPanel()
    panel.set_track(TimingTrack(lines=[line]))

    item = panel.table_widget.item(0, COL_CONTENT)
    assert item is not None
    assert item.text() == "歌◆詞"
    assert not item.icon().isNull()
    assert "行内导唱符：1 个" in item.toolTip()
    assert "".join(char.text for char in line.chars) == "歌h詞"
    panel.close()


def test_project_reload_skips_replacement_when_source_prefix_changed(tmp_path):
    symbol = replace(_symbol(tmp_path), count=1, replacement_prefix=("h",))
    payload = guide_symbol_to_dict(symbol)
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)]),
            TimingLine(chars=[TimingChar("t", 3000), TimingChar("詞", 4000)]),
        ]
    )

    result = apply_track_project_data(
        track,
        Style(),
        {"line_guide_symbols": [payload, payload]},
    )

    assert result.guide_symbol_mismatches == (1,)
    assert track.lines[0].guide_symbol == symbol
    assert track.lines[1].guide_symbol is None


def test_batch_prefix_replacement_is_one_undoable_command(tmp_path, monkeypatch):
    _symbol(tmp_path)
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)]),
            TimingLine(chars=[TimingChar("h", 3000), TimingChar("詞", 4100)]),
        ]
    )
    matches = detect_guide_prefix_matches(track, "h")

    class AcceptedDialog(_ApplyingDialogStub):

        def before_path(self):
            return tmp_path / "lead.svg"

        def after_path(self):
            return None

        def bitmap_options(self):
            return {"zoom_value": 80, "margin_left_px": -7, "margin_right_px": 10, "margin_bottom_px": 4}

        def selected_matches(self):
            return matches

    monkeypatch.setattr(
        main_window_module, "GuidePrefixReplaceDialog", AcceptedDialog
    )
    monkeypatch.setattr(
        main_window_module,
        "choose_guide_role_scheme",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        main_window_module.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    monkeypatch.setenv(
        "KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings")
    )
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    window._lyrics_panel.set_track(track)

    window._on_guide_prefix_replace_requested()

    assert all(line.guide_symbol is not None for line in track.lines)
    assert len(window._undo_stack) == 1
    window._undo_edit()
    assert all(line.guide_symbol is None for line in track.lines)
    window._redo_edit()
    assert all(line.guide_symbol is not None for line in track.lines)
    for line in track.lines:
        guide = line.guide_symbol
        assert (guide.bitmap_zoom_percent, guide.bitmap_margin_left_px,
                guide.bitmap_margin_right_px, guide.bitmap_margin_bottom_px) == (80, -7, 10, 4)
    window.close()


def test_batch_non_prefix_replacement_uses_inline_svg_and_is_undoable(
    tmp_path, monkeypatch
):
    _symbol(tmp_path)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", 1000),
                    TimingChar("h", 1500),
                    TimingChar("h", 1800),
                    TimingChar("詞", 2300),
                ],
                end_ms=2800,
            )
        ]
    )
    matches = detect_guide_prefix_matches(
        track, "h", include_non_prefix=True
    )

    class AcceptedDialog(_ApplyingDialogStub):

        def before_path(self):
            return tmp_path / "lead.svg"

        def after_path(self):
            return None

        def bitmap_options(self):
            return {}

        def selected_matches(self):
            return matches

    monkeypatch.setattr(
        main_window_module, "GuidePrefixReplaceDialog", AcceptedDialog
    )
    monkeypatch.setattr(
        main_window_module,
        "choose_guide_role_scheme",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        main_window_module.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    window._lyrics_panel.set_track(track)

    window._on_guide_prefix_replace_requested()

    assert set(track.lines[0].inline_guide_symbols) == {1, 2}
    assert track.lines[0].guide_symbol is None
    assert len(window._undo_stack) == 1
    window._undo_edit()
    assert track.lines[0].inline_guide_symbols == {}
    window._redo_edit()
    assert set(track.lines[0].inline_guide_symbols) == {1, 2}
    window.close()


def test_batch_replacement_overwrites_existing_prefix_and_inline_guides(
    tmp_path, monkeypatch
):
    base = _symbol(tmp_path)
    old = replace(base, name="old")
    prefix_old = replace(old, replacement_prefix=("h",))
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("h", 1000), TimingChar("歌", 2000)],
                guide_symbol=prefix_old,
            ),
            TimingLine(
                chars=[
                    TimingChar("詞", 3000),
                    TimingChar("h", 3500),
                    TimingChar("終", 4000),
                ],
                inline_guide_symbols={1: old},
            ),
        ]
    )
    matches = detect_guide_prefix_matches(track, "h", include_non_prefix=True)

    class AcceptedDialog(_ApplyingDialogStub):

        def before_path(self):
            return tmp_path / "lead.svg"

        def after_path(self):
            return None

        def bitmap_options(self):
            return {}

        def selected_matches(self):
            return matches

    monkeypatch.setattr(
        main_window_module, "GuidePrefixReplaceDialog", AcceptedDialog
    )
    monkeypatch.setattr(
        main_window_module,
        "choose_guide_role_scheme",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        main_window_module.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    window._lyrics_panel.set_track(track)

    window._on_guide_prefix_replace_requested()

    assert track.lines[0].guide_symbol is not None
    assert track.lines[0].guide_symbol.name == "lead"
    assert track.lines[1].inline_guide_symbols[1].name == "lead"
    window._undo_edit()
    assert track.lines[0].guide_symbol == prefix_old
    assert track.lines[1].inline_guide_symbols == {1: old}
    window.close()


def test_batch_role_scheme_only_changes_selected_marker_spans_and_is_undoable(
    tmp_path, monkeypatch
):
    prefix_symbol = replace(
        _symbol(tmp_path),
        replacement_prefix=("h",),
        role_labels=("旧角色",),
    )
    inline_symbol = replace(_symbol(tmp_path), name="inline")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("h", 1000, role_label="旧角色"),
                    TimingChar("歌", 2000, role_label="正文"),
                ],
                guide_symbol=prefix_symbol,
            ),
            TimingLine(
                chars=[
                    TimingChar("h", 3000),
                    TimingChar("詞", 4000, role_label="正文"),
                ]
            ),
            TimingLine(
                chars=[
                    TimingChar("句", 5000, role_label="正文"),
                    TimingChar("h", 5500),
                    TimingChar("末", 6000, role_label="正文"),
                ],
                inline_guide_symbols={1: inline_symbol},
            ),
        ]
    )
    matches = detect_guide_prefix_matches(track, "h", include_non_prefix=True)
    monkeypatch.setattr(
        main_window_module.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    window._lyrics_panel.set_track(track)

    assert window._apply_guide_match_role_scheme(matches, "角色A")

    assert track.lines[0].chars[0].role_label == "角色A"
    assert guide_symbol_role_labels(track.lines[0].guide_symbol) == ("角色A",)
    assert track.lines[1].chars[0].role_label == "角色A"
    assert track.lines[2].chars[1].role_label == "角色A"
    assert track.lines[0].chars[1].role_label == "正文"
    assert track.lines[1].chars[1].role_label == "正文"
    assert track.lines[2].chars[0].role_label == "正文"
    assert track.lines[2].chars[2].role_label == "正文"
    assert window._undo_stack[-1][0] == "inline_roles_batch"

    window._undo_edit()
    assert track.lines[0].chars[0].role_label == "旧角色"
    assert guide_symbol_role_labels(track.lines[0].guide_symbol) == ("旧角色",)
    assert track.lines[1].chars[0].role_label is None
    assert track.lines[2].chars[1].role_label is None
    window._redo_edit()
    assert track.lines[0].chars[0].role_label == "角色A"
    assert track.lines[1].chars[0].role_label == "角色A"
    assert track.lines[2].chars[1].role_label == "角色A"
    window.close()


def test_batch_replacement_prompts_to_apply_existing_role_scheme(
    tmp_path, monkeypatch
):
    _symbol(tmp_path)
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])
        ]
    )
    matches = detect_guide_prefix_matches(track, "h")

    class AcceptedDialog(_ApplyingDialogStub):

        def before_path(self):
            return tmp_path / "lead.svg"

        def after_path(self):
            return None

        def bitmap_options(self):
            return {}

        def selected_matches(self):
            return matches

    prompts: list[str] = []
    monkeypatch.setattr(
        main_window_module, "GuidePrefixReplaceDialog", AcceptedDialog
    )
    monkeypatch.setattr(
        main_window_module,
        "choose_guide_role_scheme",
        lambda _roles, **kwargs: prompts.append(kwargs["prompt"]) or "角色A",
    )
    monkeypatch.setattr(
        main_window_module.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._style = replace(
        window._style,
        custom_style_schemes={
            **window._style.custom_style_schemes,
            "角色A": SubtitleStyleScheme(),
        },
    )
    window._property_panel.set_style(window._style)
    window._timing_track = track
    window._lyrics_panel.set_track(track)

    window._on_guide_prefix_replace_requested()

    assert prompts and "刚刚批量替换" in prompts[0]
    assert track.lines[0].guide_symbol is not None
    assert guide_symbol_role_labels(track.lines[0].guide_symbol) == ("角色A",)
    assert track.lines[0].chars[0].role_label == "角色A"
    assert [command[0] for command in window._undo_stack[-2:]] == [
        "guide_replacements",
        "inline_roles_batch",
    ]
    window.close()


def test_inline_char_replacement_is_one_undoable_command(tmp_path, monkeypatch):
    symbol = _symbol(tmp_path)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1000), TimingChar("x", 1500)], end_ms=2000
            )
        ]
    )
    monkeypatch.setattr(
        main_window_module.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    window._lyrics_panel.set_track(track)

    window._on_inline_char_edit_changed(0, None, [None, None], [None, symbol])

    assert track.lines[0].inline_guide_symbols == {1: symbol}
    assert len(window._undo_stack) == 1
    window._undo_edit()
    assert track.lines[0].inline_guide_symbols == {}
    window._redo_edit()
    assert track.lines[0].inline_guide_symbols == {1: symbol}
    window.close()


def test_project_payload_keeps_optional_line_guide_symbols(tmp_path):
    symbol = _symbol(tmp_path)
    row = guide_symbol_to_dict(replace(symbol, role_label="角色A"))

    payload = project_payload(
        subtitle_path=None,
        video_path=None,
        audio_path=None,
        style={},
        screen={},
        selected_scheme_key="default",
        output={},
        line_guide_symbols=[row, None],
    )

    assert guide_symbol_from_dict(payload["line_guide_symbols"][0]) == replace(
        symbol, role_label="角色A"
    )
    assert payload["line_guide_symbols"][1] is None


def test_project_payload_and_reload_keep_inline_guide_symbols(tmp_path):
    symbol = replace(_symbol(tmp_path), bitmap_zoom_percent=135, bitmap_margin_left_px=8,
                     bitmap_margin_right_px=-16, bitmap_margin_bottom_px=-4)
    row = {"1": guide_symbol_to_dict(symbol)}

    payload = project_payload(
        subtitle_path=None,
        video_path=None,
        audio_path=None,
        style={},
        screen={},
        selected_scheme_key="default",
        output={},
        line_inline_guide_symbols=[row, None],
    )
    track = TimingTrack(
        lines=[
            TimingLine(chars=[TimingChar("歌", 1000), TimingChar("h", 1500)]),
            TimingLine(chars=[TimingChar("詞", 2000)]),
        ]
    )

    apply_track_project_data(
        track,
        Style(),
        {"line_inline_guide_symbols": payload["line_inline_guide_symbols"]},
    )

    assert track.lines[0].inline_guide_symbols == {1: symbol}
    assert track.lines[1].inline_guide_symbols == {}


def test_project_reload_keeps_bitmap_inline_guide_symbols(tmp_path):
    symbol = _bitmap_symbol(tmp_path)
    payload = [{"0": guide_symbol_to_dict(symbol)}]
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("x", 1000)])])

    apply_track_project_data(
        track,
        Style(),
        {"line_inline_guide_symbols": payload},
    )

    assert track.lines[0].inline_guide_symbols == {0: symbol}


def test_prefix_match_with_avatar_guide_stays_replaceable(tmp_path):
    """不占字符的行前小头像不该被标成"已有导唱符"（那会默认取消勾选）。"""
    avatar = _bitmap_symbol(tmp_path)
    prefix_symbol = replace(_symbol(tmp_path), replacement_prefix=("h",))
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("h", 1000), TimingChar("歌", 2000)],
                guide_symbol=avatar,
            ),
            TimingLine(
                chars=[TimingChar("h", 3000), TimingChar("詞", 4000)],
                guide_symbol=prefix_symbol,
            ),
        ]
    )

    matches = detect_guide_prefix_matches(track, "h")

    assert [match.has_guide_symbol for match in matches] == [False, True]


def test_char_dialog_svg_keeps_inline_bitmap_avatar(tmp_path, monkeypatch):
    """行内已有小头像时，逐字符 SVG 替换不能整条被拒（旧行为：什么也没发生）。"""
    svg = _symbol(tmp_path)
    avatar = replace(_bitmap_symbol(tmp_path), prefix_timing="pre_roll")
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1000), TimingChar("詞", 2000)],
                end_ms=2600,
                inline_guide_symbols={0: avatar},
            )
        ]
    )
    monkeypatch.setattr(
        main_window_module.SubtitleRenderWindow,
        "_resolve_ffprobe_path",
        lambda self: "ffprobe",
    )
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path / "settings"))
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    window._lyrics_panel.set_track(track)

    window._on_inline_char_edit_changed(0, None, [None, None], [avatar, svg])

    assert track.lines[0].inline_guide_symbols == {0: avatar, 1: svg}
    window._undo_edit()
    assert track.lines[0].inline_guide_symbols == {0: avatar}
    window._redo_edit()
    assert track.lines[0].inline_guide_symbols == {0: avatar, 1: svg}
    window.close()


def test_project_payload_keeps_bitmap_inline_guide_symbols(tmp_path):
    """位图小头像没有轮廓数据，保存时不能被当成空导唱符丢掉。"""
    avatar = _bitmap_symbol(tmp_path)
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar("歌", 1000), TimingChar("詞", 2000)],
                inline_guide_symbols={1: avatar},
            )
        ]
    )

    rows = SubtitleRenderWindow._inline_guide_symbol_rows(track)

    assert rows == [{"1": guide_symbol_to_dict(avatar)}]


def test_svg_import_rejects_non_finite_coordinates(tmp_path):
    """NaN/∞ 轮廓会让渲染 IR 序列化出非法 JSON（sidecar "illegal number"）
    并同时破坏 QPainter 路径，导入阶段必须拒绝（含归一化变换放大出的 ∞/NaN）。"""
    path = tmp_path / "nan.svg"
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        '<path d="M0,0 C1e400,1e400 10,10 20,20 Z"/></svg>',
        encoding="utf-8",
    )
    with pytest.raises(GuideSymbolImportError):
        import_svg_guide_symbol(path)


def test_guide_symbol_from_dict_rejects_non_finite_coordinates():
    """项目文件里的 NaN 轮廓在反序列化时整符丢弃，不进渲染管线。"""
    payload = guide_symbol_to_dict(
        _symbol_dict_fallback()
    )
    payload["path_commands"] = [["M", 0.0, 0.0], ["L", float("nan"), 10.0], ["Z"]]
    assert guide_symbol_from_dict(payload) is None


def _symbol_dict_fallback() -> GuideSymbol:
    return GuideSymbol(
        path_commands=(("M", 0.0, 0.0), ("L", 10.0, -10.0), ("Z",)),
        duration_ms=400,
    )


def test_replacement_anchor_round_trips_through_serialization():
    symbol = GuideSymbol(
        path_commands=(("M", 0.0, 0.0), ("L", 10.0, -10.0), ("Z",)),
        replacement_prefix=("h", "h"),
        replacement_anchor=("あ", "か"),
        count=2,
    )
    restored = guide_symbol_from_dict(guide_symbol_to_dict(symbol))
    assert restored == symbol
    assert restored.replacement_anchor == ("あ", "か")

    plain = GuideSymbol(
        path_commands=(("M", 0.0, 0.0), ("L", 10.0, -10.0), ("Z",)),
    )
    assert "replacement_anchor" not in guide_symbol_to_dict(plain)


def test_replacement_symbol_for_match_records_anchor(tmp_path):
    """批量替换对话框生成的符号要带上可见文字锚点（防换行错位）。"""
    from krok_helper.subtitle_render.frontend.dialogs.guide_replacement import (
        detect_guide_prefix_matches,
        replacement_symbol_for_match,
    )

    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("h", 0),
                    TimingChar("h", 500),
                    TimingChar("歌", 1000),
                    TimingChar("词", 1500),
                ],
                end_ms=2000,
            )
        ]
    )
    matches = detect_guide_prefix_matches(track, "h")
    assert len(matches) == 1
    symbol = replacement_symbol_for_match(_symbol(tmp_path), track.lines[0], matches[0])
    assert symbol is not None
    assert symbol.replacement_prefix == ("h", "h")
    assert symbol.replacement_anchor == ("歌", "词")


def test_scaled_guide_symbol_path_matches_composed_transform(tmp_path):
    """公开契约：先按字号缩放、再平移到 (left, baseline) 的复合变换语义。

    将来若重新引入按 (symbol, pixel_size) 的缩放缓存，必须保持该等价性
    （直接缓存曾因大轮廓哈希成本反而变慢而被移除，见实现处注释）。
    """
    from PyQt6.QtGui import QTransform

    from krok_helper.subtitle_render.sources.guide_symbols import (
        scaled_guide_symbol_path,
    )

    symbol = _symbol(tmp_path)
    cache_result = scaled_guide_symbol_path(
        symbol, pixel_size=64, left=37.5, baseline_y=200.25
    )
    legacy = QTransform()
    legacy.translate(37.5, 200.25)
    scale = 64.0 / max(int(symbol.units_per_em), 1)
    legacy.scale(scale, scale)
    expected = legacy.map(guide_symbol_path(symbol))

    assert cache_result.elementCount() == expected.elementCount()
    for index in range(cache_result.elementCount()):
        got = cache_result.elementAt(index)
        want = expected.elementAt(index)
        assert got.x == pytest.approx(want.x, abs=1e-9)
        assert got.y == pytest.approx(want.y, abs=1e-9)


def test_batch_replace_stays_open_reapplies_and_preserves_undo(tmp_path, monkeypatch):
    path = _write_png(tmp_path / "guide.png", "#FF0000")
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])])
    monkeypatch.setattr(main_window_module.SubtitleRenderWindow, "_resolve_ffprobe_path", lambda self: "ffprobe")
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    parents = []
    preview_tracks = []
    original_set_track = window._preview_panel.set_track
    def preview(updated):
        preview_tracks.append(updated)
        original_set_track(updated)
    monkeypatch.setattr(window._preview_panel, "set_track", preview)
    def choose(_roles, **kwargs):
        dialog = kwargs["parent"]
        assert dialog.isVisible()
        assert not dialog.ok_button.isEnabled()  # No reentrant Apply while choosing a role.
        parents.append(dialog)
        return None
    monkeypatch.setattr(main_window_module, "choose_guide_role_scheme", choose)
    def drive(dialog):
        dialog.show()
        dialog.set_before_path(path)
        dialog.ok_button.click()
        assert dialog.isVisible()
        assert track.lines[0].guide_symbol.bitmap_margin_left_px == 0
        assert len(dialog.selected_matches()) == 1
        dialog.options_row.offset_x_edit.setText("25")
        dialog.options_row.offset_y_edit.setText("-100")
        dialog.ok_button.click()
        assert dialog.isVisible()
        symbol = track.lines[0].guide_symbol
        assert (symbol.bitmap_margin_left_px, symbol.bitmap_margin_right_px, symbol.bitmap_margin_bottom_px) == (25, -25, 100)
        assert len(window._undo_stack) == 2
        dialog.ok_button.click()
        assert len(window._undo_stack) == 2  # Identical Apply is not another edit.
        window._undo_edit()
        assert track.lines[0].guide_symbol.bitmap_margin_left_px == 0
        window._redo_edit()
        assert track.lines[0].guide_symbol.bitmap_margin_left_px == 25
        dialog.reject()
        return QDialog.DialogCode.Rejected
    monkeypatch.setattr(GuidePrefixReplaceDialog, "exec", drive)
    try:
        window._on_guide_prefix_replace_requested()
        assert len(parents) == 3
        assert all(updated is track for updated in preview_tracks)
        assert len(preview_tracks) >= 2
        assert track.lines[0].guide_symbol.bitmap_margin_left_px == 25
    finally:
        window.close()


def test_batch_replace_error_keeps_window_and_original_track(tmp_path, monkeypatch):
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])])
    monkeypatch.setattr(main_window_module.SubtitleRenderWindow, "_resolve_ffprobe_path", lambda self: "ffprobe")
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    errors = []
    monkeypatch.setattr(main_window_module, "fluent_error", lambda parent, *message: errors.append((parent, message)))
    def drive(dialog):
        dialog.show()
        dialog.set_before_path(tmp_path / "missing.png")
        dialog.ok_button.click()
        assert dialog.isVisible() and dialog.ok_button.isEnabled()
        assert errors and errors[0][0] is dialog
        assert track.lines[0].guide_symbol is None
        assert not window._undo_stack
        dialog.reject()
        return QDialog.DialogCode.Rejected
    monkeypatch.setattr(GuidePrefixReplaceDialog, "exec", drive)
    try:
        window._on_guide_prefix_replace_requested()
    finally:
        window.close()


def test_open_batch_dialog_refuses_other_sources_and_late_role_apply(tmp_path, monkeypatch):
    path = _write_png(tmp_path / "guide.png", "#FF0000")
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])])
    other = TimingTrack(lines=[TimingLine(chars=[TimingChar("h", 3000), TimingChar("詞", 4000)])])
    active = [track]
    monkeypatch.setattr(main_window_module.SubtitleRenderWindow, "_resolve_ffprobe_path", lambda self: "ffprobe")
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    monkeypatch.setattr(window, "_active_track", lambda: active[0])
    warnings, roles = [], []
    monkeypatch.setattr(main_window_module, "fluent_warning", lambda *_args: warnings.append(True))
    monkeypatch.setattr(window, "_apply_guide_match_role_scheme", lambda *args: roles.append(args))
    def choose(_roles, **kwargs):
        assert kwargs["parent"].isVisible()
        active[0] = other  # A modeless role popup must recheck its source on return.
        return "角色A"
    monkeypatch.setattr(main_window_module, "choose_guide_role_scheme", choose)
    def drive(dialog):
        dialog.show()
        dialog.set_before_path(path)
        active[0] = other
        dialog.ok_button.click()
        dialog.roleSchemeApplyRequested.emit(dialog.selected_matches(), "角色A")
        assert track.lines[0].guide_symbol is other.lines[0].guide_symbol is None
        assert not roles and not window._undo_stack
        active[0] = track
        dialog.ok_button.click()
        assert track.lines[0].guide_symbol is not None
        assert other.lines[0].guide_symbol is None
        assert not roles and len(warnings) == 3
        dialog.reject()
        return QDialog.DialogCode.Rejected
    monkeypatch.setattr(GuidePrefixReplaceDialog, "exec", drive)
    try:
        window._on_guide_prefix_replace_requested()
    finally:
        active[0] = track
        window.close()


def test_project_suppression_skips_only_automatic_role_prompt(tmp_path, monkeypatch):
    path = _write_png(tmp_path / "guide.png", "#FF0000")
    track = TimingTrack(lines=[TimingLine(chars=[TimingChar("h", 1000), TimingChar("歌", 2000)])])
    monkeypatch.setattr(main_window_module.SubtitleRenderWindow, "_resolve_ffprobe_path", lambda self: "ffprobe")
    window = main_window_module.SubtitleRenderWindow(embedded=False)
    window._timing_track = track
    window._style = replace(window._style, custom_style_schemes={"角色A": SubtitleStyleScheme()})
    automatic, manual = [], []
    def automatic_choice(_roles, **kwargs):
        automatic.append(True)
        kwargs["on_do_not_prompt"](True)
        return None
    def manual_choice(_roles, **kwargs):
        manual.append(True)
        return "角色A"
    monkeypatch.setattr(main_window_module, "choose_guide_role_scheme", automatic_choice)
    monkeypatch.setattr(guide_replacement_module, "choose_guide_role_scheme", manual_choice)
    def drive(dialog):
        dialog.show()
        dialog.set_before_path(path)
        dialog.ok_button.click()
        assert window._project_session.suppress_guide_role_prompt
        dialog.options_row.offset_x_edit.setText("25")
        dialog.ok_button.click()
        assert automatic == [True]
        assert track.lines[0].guide_symbol.bitmap_margin_left_px == 25
        dialog.batch_role_button.click()
        assert manual == [True]
        assert track.lines[0].chars[0].role_label == "角色A"
        window._project_session.begin_generation()
        dialog.ok_button.click()
        assert automatic == [True, True]
        dialog.reject()
        return QDialog.DialogCode.Rejected
    monkeypatch.setattr(GuidePrefixReplaceDialog, "exec", drive)
    try:
        window._on_guide_prefix_replace_requested()
    finally:
        window.close()
