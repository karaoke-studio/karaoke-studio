from __future__ import annotations

from dataclasses import replace
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QSize
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QWidget

from krok_helper.subtitle_render.engine.layout.page.plan import (
    project_page_plan_to_legacy_fields,
)
from krok_helper.subtitle_render.frontend.editor.lyrics_list import (
    COL_CONTENT,
    COL_EFFECT,
    COL_LANE,
    COL_LAYOUT,
    COL_ROLE,
    DETAIL_ROLE,
    LyricsPanel,
)
from krok_helper.subtitle_render.frontend.main_window import (
    _SubtitleLoadingSettingsDialog,
)
from krok_helper.subtitle_render.domain.models import (
    Style,
    SubtitleLoadingSettings,
    TimingChar,
    TimingLine,
    TimingTrack,
    TitleOverlay,
    TrackPage,
    TrackPagePlan,
    TrackSection,
)


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


def _track() -> TimingTrack:
    track = TimingTrack(
        lines=[
            TimingLine(
                chars=[TimingChar(str(index), index * 1000)],
                end_ms=index * 1000 + 500,
            )
            for index in range(4)
        ]
    )
    track.page_plan = TrackPagePlan(
        [TrackSection([TrackPage(2, "default"), TrackPage(2, "default")])]
    )
    project_page_plan_to_legacy_fields(track, Style())
    return track


def test_page_column_layout_column_and_boundary_drag_mapping(qapp):
    panel = LyricsPanel()
    panel.set_style(Style())
    panel.set_track(_track())
    table = panel.table_widget

    assert table.columnCount() == 5
    assert [table.item(row, COL_LANE).text() for row in range(table.rowCount())] == [
        "第 1 段",
        "P1",
        "P1",
        "P2",
        "P2",
    ]
    assert table.item(0, COL_LANE).data(DETAIL_ROLE) == "2 页 · 4 行"
    # 每行都存着页号和布局名，但只在页首行画出来，分页线也只画在两页之间。
    assert [panel.shows_page_value(row) for row in range(1, 5)] == [True, False, True, False]
    assert [panel.starts_page(row) for row in range(1, 5)] == [False, False, True, False]
    assert table.item(1, COL_LAYOUT).text() == "2 行布局（默认）"
    assert panel._page_boundary_move_for_drag(3, 2) == (0, 0, 1)

    def selected_rows():
        return {item.row() for item in table.selectedItems()}

    clicked = []
    panel.rowClicked.connect(clicked.append)
    panel._on_cell_clicked(4, COL_LANE)
    assert selected_rows() == {3, 4}
    assert clicked == [2]  # 跳到该页第一句，而不是被点的那一行
    panel._on_cell_clicked(0, COL_LANE)
    assert selected_rows() == {0, 1, 2, 3, 4}
    panel.deleteLater()
    qapp.processEvents()


def test_ctrl_click_on_page_numbers_adds_and_removes_whole_pages(qapp, qtbot):
    from PyQt6.QtCore import Qt

    panel = LyricsPanel()
    qtbot.addWidget(panel)
    panel.set_style(Style())
    panel.set_track(_track())
    panel.resize(660, 420)
    panel.show()
    table = panel.table_widget

    def click(row, modifier=Qt.KeyboardModifier.NoModifier):
        # 整页选择读的是当前修饰键状态，要让真实的按键事件先更新它。
        point = table.visualItemRect(table.item(row, COL_LANE)).center()
        qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, modifier, point)
        return {item.row() for item in table.selectedItems()}

    assert click(2) == {1, 2}
    assert click(3, Qt.KeyboardModifier.ControlModifier) == {1, 2, 3, 4}
    assert click(1, Qt.KeyboardModifier.ControlModifier) == {3, 4}


def test_playback_position_marks_only_the_line_being_sung(qapp):
    track = _track()  # 每行从 index 秒唱到 index + 0.5 秒
    panel = LyricsPanel()
    panel.set_style(Style())
    panel.set_track(track)

    def playing():
        return [row for row in range(1, 5) if panel.is_playing_row(row)]

    for ms, expected in ((0, [1]), (499, [1]), (500, []), (1200, [2]), (3100, [4]), (200, [1])):
        panel.set_time(ms)
        assert playing() == expected, ms

    # 换字幕源后按新时间轴重算，不沿用旧结果；标题没有时间轴。
    panel.set_time(1200)
    later = _track()
    later.lines[1].chars[0].start_ms = 1400
    panel.set_track(later)
    assert playing() == []
    panel.set_time(1450)
    assert playing() == [2]
    panel.set_title(TitleOverlay(enabled=True, text_template="标题"))
    panel.set_time(0)
    assert not panel.is_playing_row(0)
    panel.deleteLater()


def test_columns_fit_role_and_layout_names_when_space_allows(qapp):
    """以前漏算内边距和色点，面板再宽角色和布局名也显示成省略号。"""
    track = _track()
    names = ["初音ミク", "とても長い役割の名前", "合唱", "合唱"]
    for line, name in zip(track.lines, names):
        line.chars[0].role_label = name
    panel = LyricsPanel()
    panel.set_style(Style())
    panel.resize(900, 420)
    panel.show()
    panel.set_track(track)
    qapp.processEvents()
    header = panel.table_widget.horizontalHeader()
    for column in (COL_ROLE, COL_LAYOUT):
        needed = max(panel._cell_width_hint(row, column) for row in range(1, 5))
        assert header.sectionSize(column) >= needed

    # 空间不够时先压别的列，歌词仍然放得下。
    track.lines[0].chars = [TimingChar(c, i * 50) for i, c in enumerate("少し長めの歌詞の一行です")]
    track.lines[0].wipe_reverse = True
    track.lines[0].volume_head_override = True
    panel.set_track(track)
    panel.resize(620, 420)
    qapp.processEvents()
    assert header.sectionSize(COL_CONTENT) >= panel._cell_width_hint(1, COL_CONTENT)
    assert header.sectionSize(COL_EFFECT) < panel._cell_width_hint(1, COL_EFFECT)
    panel.close()
    panel.deleteLater()


def _content_alignments(panel) -> list[str]:
    from PyQt6.QtCore import Qt

    names = {
        Qt.AlignmentFlag.AlignLeft: "left",
        Qt.AlignmentFlag.AlignHCenter: "center",
        Qt.AlignmentFlag.AlignRight: "right",
    }
    table = panel.table_widget
    return [
        names[table.item(row, COL_CONTENT).textAlignment() & Qt.AlignmentFlag.AlignHorizontal_Mask]
        for row in range(table.rowCount()) if panel.row_kind(row) == "lyric"
    ]


def test_lyrics_sit_where_their_layout_puts_them_on_screen(qapp):
    """三行页左中右、四行页左右左右，一眼看得出每行在画面的哪一侧。"""
    from krok_helper.subtitle_render.domain.models import default_page_layouts

    style = Style(layouts=default_page_layouts(), line_y_position="bottom")
    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("歌", i * 1000)], end_ms=i * 1000 + 500) for i in range(10)
    ])
    track.page_plan = TrackPagePlan([TrackSection([
        TrackPage(3, "builtin-3"), TrackPage(4, "builtin-4"), TrackPage(2, "default"), TrackPage(1, "default"),
    ])])
    project_page_plan_to_legacy_fields(track, style)
    panel = LyricsPanel()
    panel.set_style(style)
    panel.set_track(track)
    expected = ["left", "center", "right", "left", "right", "left", "right", "left", "right", "center"]
    assert _content_alignments(panel) == expected

    # 改布局参数后跟着变：关掉智能水平后，单行页不再居中。
    panel.set_style(replace(style, smart_horizontal="none"))
    assert _content_alignments(panel) == [*expected[:-1], "left"]
    panel.set_style(replace(style, line_alignments=["right", "center"]))
    assert _content_alignments(panel)[7:9] == ["right", "center"]

    # 画出来的位置也要对：文字左缘依次右移，右对齐的一行贴着内容列右缘。
    panel.set_style(style)
    panel.resize(700, 420)
    panel.show()
    qapp.processEvents()
    table = panel.table_widget

    def ink(row):
        rect = table.visualItemRect(table.item(row, COL_CONTENT))
        image = table.viewport().grab(rect).toImage()
        ratio, middle = image.devicePixelRatio(), image.height() // 2
        background = image.pixelColor(image.width() - 2, middle)
        columns = [
            x for x in range(round(16 * ratio), image.width())
            if any(image.pixelColor(x, y) != background for y in range(middle - 6, middle + 6))
        ]
        return columns[0] / ratio, columns[-1] / ratio, rect.width()

    first, second, third = ink(1), ink(2), ink(3)
    assert first[0] < 40
    assert first[0] < second[0] < third[0]
    assert abs((second[0] + second[1]) / 2 - second[2] / 2) < 20
    assert third[2] - third[1] < 20
    panel.close()
    panel.deleteLater()


@pytest.mark.parametrize("explicit_plan", [True, False])
def test_short_page_shows_the_same_sides_as_the_video(qapp, explicit_plan):
    """三行布局靠下只排两行时是「中、右」，行位提示也写画面上的实际行。"""
    style = Style(line_alignments=["left", "center", "right"], line_y_position="bottom")
    track = TimingTrack(lines=[
        TimingLine(chars=[TimingChar("歌", i * 1000)], end_ms=i * 1000 + 500) for i in range(5)
    ])
    if explicit_plan:
        track.page_plan = TrackPagePlan([TrackSection([TrackPage(3), TrackPage(2)])])
        project_page_plan_to_legacy_fields(track, style)
    else:
        track.lines[3].break_before = "page"
    panel = LyricsPanel()
    panel.set_style(style)
    panel.set_track(track)
    assert _content_alignments(panel) == ["left", "center", "right", "center", "right"]
    assert panel._render_lanes == [0, 1, 2, 1, 2]
    panel.deleteLater()


def test_hovering_a_lyric_tells_its_line_number(qapp):
    """行号与诊断信息一致：按字幕源计数，空行也算。"""
    from krok_helper.localization import apply_language
    from krok_helper.subtitle_render.domain.timing import GuideSymbol
    from krok_helper.subtitle_render.engine.layout.line_locator import line_label

    track = _track()
    track.lines.insert(2, TimingLine(is_blank=True))
    track.lines[1].guide_symbol = GuideSymbol(name="圆点", count=3)
    panel = LyricsPanel()
    panel.set_style(Style())
    panel.set_track(track)

    def tips():
        table = panel.table_widget
        return [
            table.item(row, COL_CONTENT).toolTip()
            for row in range(table.rowCount()) if panel.row_kind(row) == "lyric"
        ]

    assert [tip.split("\n")[0] for tip in tips()] == ["第 1 行", "第 2 行", "第 4 行", "第 5 行"]
    assert "圆点" in tips()[1].split("\n")[1]  # 原有的导唱符说明排在行号下面
    assert tips()[2] in str(line_label(track, Style(), 3))
    panel.refresh_row_role(3)
    assert tips()[2] == "第 4 行"
    try:
        apply_language("en_US")
        panel.retranslate_ui()
        assert tips()[0] == "Line 1"
    finally:
        apply_language("zh_CN")
    panel.deleteLater()


def test_title_rows_follow_the_title_layout(qapp):
    from krok_helper.subtitle_render.domain.models import LyricsLayout

    panel = LyricsPanel()
    panel.set_style(Style(layouts=[LyricsLayout(name="标题", layout_id="t", line_alignments=["center", "right"])]))
    panel.set_title(TitleOverlay(enabled=True, text_template="曲名\n作词\n作曲", layout_index=1))
    assert _content_alignments(panel) == ["center", "right", "right"]  # 多出的行跟随最后一行
    panel.deleteLater()


def test_effect_column_only_labels_what_the_line_changes(qapp):
    from krok_helper.subtitle_render.domain.timing import LineAnimationOverride

    track = _track()
    track.lines[1].animation_override = LineAnimationOverride(entry_anim="utopia", exit_anim="fade")
    track.lines[2].wipe_reverse = True
    track.lines[2].lit_head_override = False
    panel = LyricsPanel()
    panel.set_style(Style())
    panel.set_track(track)
    items = [panel.table_widget.item(row, COL_EFFECT) for row in range(1, 5)]
    assert [item.data(DETAIL_ROLE) for item in items] == [
        "", "Utopia / 淡出", "反向走字 · 指示灯特效强制关", "",
    ]
    assert items[0].text().startswith("全局：")  # 完整摘要仍在提示和无障碍文本里
    assert items[0].text() in items[0].toolTip()
    panel.deleteLater()


def test_content_band_shows_wiped_colors_and_follows_role_edits(qapp):
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme

    style = Style(fill_color="#112233", custom_style_schemes={
        "A": SubtitleStyleScheme(base_color="#FFFFFF", fill_color="#FF0000"),
        "B": SubtitleStyleScheme(base_color="#FFFFFF", fill_color="#0000FF"),
    })
    track = _track()
    track.lines[0].chars = [TimingChar("あ", 0, role_label="A"), TimingChar("い", 200, role_label="B")]
    panel = LyricsPanel()
    panel.set_style(style)
    panel.set_track(track)

    def band(row):
        return [color.name() for color in panel.band_colors(row)]

    assert band(1) == ["#ff0000", "#0000ff"]
    assert band(2) == ["#112233"]

    track.lines[1].chars[0].role_label = "B"
    panel.refresh_row_role(1)
    assert band(2) == ["#0000ff"]
    panel.set_style(replace(style, custom_style_schemes={
        **style.custom_style_schemes, "B": SubtitleStyleScheme(base_color="#FFFFFF", fill_color="#00FF00"),
    }))
    assert band(2) == ["#00ff00"]
    panel.deleteLater()


@pytest.mark.parametrize("explicit_plan", [False, True])
def test_lyrics_group_tint_follows_computed_pages(qapp, explicit_plan):
    track = _track()
    if not explicit_plan:
        track.page_plan = None
    panel = LyricsPanel()
    panel.set_style(Style())
    panel.set_track(track)
    tinted = [i for i in range(panel.table_widget.rowCount()) if panel._group_bg_for_row(i) is not None]
    assert tinted == ([3, 4] if explicit_plan else [2, 3])
    panel.deleteLater()


def test_lyrics_header_follows_live_theme_without_replacing_rows(qapp):
    from krok_helper.theme_workbench import ThemeMode, theme

    panel = LyricsPanel()
    panel.set_track(_track())
    panel.resize(660, 420)
    panel.show()
    table = panel.table_widget
    table.selectRow(2)
    item = table.item(2, COL_CONTENT)
    original = theme.mode
    try:
        for mode in (ThemeMode.LIGHT, ThemeMode.DARK, ThemeMode.LIGHT):
            theme.mode = mode
            qapp.processEvents()
            image = table.horizontalHeader().grab().toImage()
            assert (image.pixelColor(5, 5).lightness() < 128) == (mode == ThemeMode.DARK)
            assert table.item(2, COL_CONTENT) is item
            assert item.isSelected()
    finally:
        theme.mode = original
        panel.close()
        panel.deleteLater()


def test_boundary_drag_mapping_allows_adjacent_sections(qapp):
    track = _track()
    track.page_plan = TrackPagePlan(
        [
            TrackSection([TrackPage(1, "builtin-1")]),
            TrackSection([TrackPage(1, "builtin-1")]),
            TrackSection([TrackPage(2, "builtin-2")]),
        ]
    )
    project_page_plan_to_legacy_fields(track, Style())
    panel = LyricsPanel()
    panel.set_style(Style())
    panel.set_track(track)

    lyric_rows = [
        row
        for row, item in enumerate(panel._presentation_rows)
        if item.track_line_index is not None
    ]
    assert panel._page_boundary_move_for_drag(lyric_rows[1], lyric_rows[0]) == (
        0,
        0,
        1,
    )
    assert panel._page_boundary_move_for_drag(lyric_rows[0], lyric_rows[1]) == (
        0,
        0,
        -1,
    )

    panel.deleteLater()
    qapp.processEvents()


def test_render_only_style_change_skips_full_table_refresh(qapp):
    """字号这类只作用于画面的字段不能触发整表刷新。

    整表刷新要为每行重建单元格、算对齐并画角色色点图标；属性面板里绝大多数
    控件都跟本表无关，跟着刷新只是白烧 GUI 线程。
    """
    panel = LyricsPanel()
    style = Style()
    panel.set_style(style)
    panel.set_track(_track())

    calls: list[int] = []
    original = panel._refresh_presentation
    panel._refresh_presentation = lambda *a, **k: (  # type: ignore[method-assign]
        calls.append(1),
        original(*a, **k),
    )[1]

    panel.set_style(replace(style, font_size_px=style.font_size_px + 10))
    assert calls == []

    # 只改色点颜色：不在编辑当下刷新，攒到停手后走角色列窄刷新，
    # 不再触发整表重绘（避免 5 列全部重写 + 整视口重绘打断输入）。
    panel.set_style(
        replace(style, font_size_px=style.font_size_px + 10, fill_color="#123456")
    )
    assert calls == []
    assert panel._swatch_refresh_timer.isActive()
    panel._flush_swatch_refresh()
    assert calls == []

    # 布局档字段立即生效但走窄刷新（轨标/对齐/布局名），不再整表；
    # 同批的色点变化由色点窄刷新就地吸收，不留下待处理刷新。
    panel.set_style(
        replace(style, fill_color="#123456", line_alignments=["left", "center", "right"])
    )
    assert calls == []  # 整表未触发
    assert not panel._swatch_refresh_timer.isActive()  # 色点已被吸收

    panel.deleteLater()
    qapp.processEvents()


def _swatch_image(icon):
    # The sample points below are in a 24x24 image, even on a scaled desktop.
    return icon.pixmap(QSize(24, 24), 1.0).toImage()


def test_swatch_flush_updates_role_column_only(qapp):
    """色点停手刷新是窄刷新：只重画角色列图标，其余列一律不碰。"""
    from PyQt6.QtCore import QPoint

    panel = LyricsPanel()
    style = Style()
    panel.set_style(style)
    panel.set_track(_track())

    lyric_row = next(
        row
        for row, item in enumerate(panel._presentation_rows)
        if item.kind == "lyric"
    )

    # 哨兵：内容 / 特效列在窄刷新后必须原样保留。
    content_item = panel.table_widget.item(lyric_row, COL_CONTENT)
    effect_item = panel.table_widget.item(lyric_row, COL_EFFECT)
    content_item.setText("sentinel-content")
    effect_item.setText("sentinel-effect")
    role_item = panel.table_widget.item(lyric_row, COL_ROLE)

    def icon_center_color() -> QColor:
        image = _swatch_image(role_item.icon())
        return image.pixelColor(QPoint(12, 12))

    before = icon_center_color()

    panel.set_style(replace(style, base_color="#FF0000"))
    panel._flush_swatch_refresh()

    after = icon_center_color()
    # 无角色行预览全局方案走字前的文字和描边，修改其一即可触发窄刷新。
    assert after.name().lower() == "#ff0000"
    assert before.name().lower() != after.name().lower()
    assert content_item.text() == "sentinel-content"
    assert effect_item.text() == "sentinel-effect"

    # 同批修改描边和布局时，布局列和角色列都要更新。
    panel.set_style(
        replace(style, base_color="#FF0000", stroke_color="#112233", line_alignments=["left", "left"])
    )
    assert icon_center_color().name().lower() == after.name().lower()
    assert _swatch_image(role_item.icon()).pixelColor(4, 12) == QColor("#112233")

    panel.deleteLater()
    qapp.processEvents()


def test_gradient_swatch_refresh_invalidates_cached_icons_without_rebuilding_rows(qapp):
    from krok_helper.subtitle_render.domain.models import KaraokeColors, KaraokeColorState, PaintFill
    from krok_helper.subtitle_render.frontend.editor.lyrics_list import _mixed_swatch_icon

    panel = LyricsPanel()
    fill = PaintFill(mode="gradient_horizontal", color="#FF5A6F",
                     gradient_stops=[(0, "#FF0000"), (100, "#0000FF")])
    state = KaraokeColorState(text=fill, stroke=PaintFill(color="#FFCC00"))
    style = Style(karaoke_colors=KaraokeColors(before=state))
    panel.set_style(style)
    panel.set_track(_track())
    role_item = panel.table_widget.item(2, COL_ROLE)
    content_item = panel.table_widget.item(2, COL_CONTENT)
    content_item.setText("sentinel")
    first = _swatch_image(role_item.icon())
    second_role = KaraokeColorState(text=PaintFill(color="#112233"), stroke=PaintFill(color="#445566"))
    first_mixed = _mixed_swatch_icon([state, second_role])
    mixed_image = _swatch_image(first_mixed)
    assert mixed_image.pixelColor(4, 12) == QColor("#FFCC00")
    assert mixed_image.pixelColor(19, 12) == QColor("#445566")
    assert mixed_image.pixelColor(13, 12) == QColor("#112233")

    changed = replace(fill, gradient_stops=[(0, "#00FF00"), (100, "#0000FF")])
    changed_state = replace(state, text=changed)
    panel.set_style(replace(style, karaoke_colors=KaraokeColors(before=changed_state)))
    panel._flush_swatch_refresh()
    current = _swatch_image(role_item.icon())
    assert current.pixelColor(7, 12).green() > first.pixelColor(7, 12).green() + 100
    assert "#00FF00" in role_item.toolTip()
    assert panel.table_widget.item(2, COL_CONTENT) is content_item
    assert content_item.text() == "sentinel"
    current_mixed = _mixed_swatch_icon([changed_state, second_role])
    assert current_mixed.cacheKey() != first_mixed.cacheKey()
    assert current_mixed.cacheKey() == _mixed_swatch_icon([changed_state, second_role]).cacheKey()
    new_stroke = replace(changed_state, stroke=PaintFill(color="#DD0022"))
    assert _mixed_swatch_icon([new_stroke, second_role]).cacheKey() != current_mixed.cacheKey()


def test_loading_settings_card_is_isolated_and_fully_described(qapp):
    parent = QWidget()
    defaults = SubtitleLoadingSettings()
    dialog = _SubtitleLoadingSettingsDialog(
        mode="global",
        effective=defaults,
        global_defaults=defaults,
        anchor=None,
        parent=parent,
    )

    assert dialog.windowTitle() == "加载字幕设置"
    assert dialog._rows_spin.minimum() == 1
    assert dialog._rows_spin.maximum() == 4
    assert dialog._gap_enabled.toolTip()
    assert dialog._gap_spin.toolTip()
    assert dialog._blank_enabled.toolTip()
    assert dialog._blank_enabled.text() == "空行识别为分段"
    assert dialog._blank_page_enabled.text() == "空行识别为分页"
    assert dialog._blank_page_enabled.toolTip()
    # 新默认：空行识别为分页开、分段关；两个方向都验证互斥联动。
    assert dialog._blank_page_enabled.isChecked()
    assert not dialog._blank_enabled.isChecked()
    dialog._blank_enabled.setChecked(True)
    assert not dialog._blank_page_enabled.isChecked()
    dialog._blank_enabled.setChecked(False)
    assert not dialog._blank_enabled.isChecked()
    dialog._blank_page_enabled.setChecked(True)
    assert dialog._blank_page_enabled.isChecked()
    assert not dialog._blank_enabled.isChecked()
    dialog._blank_enabled.setChecked(True)
    assert not dialog._blank_page_enabled.isChecked()
    dialog._blank_page_enabled.setChecked(True)
    assert "也使用 3 行默认布局" in dialog._rows_spin.toolTip()
    assert dialog._actual_rows_layout.text() == "根据实际行数分配布局"
    assert dialog._actual_rows_layout.toolTip()
    assert not dialog._actual_rows_layout.isChecked()
    assert dialog._sug_offset_check.text() == "读取 .sug 时应用打轴模块的软件导出补偿"
    assert dialog._sug_offset_check.toolTip()
    assert dialog._sug_offset_check.isChecked()
    dialog._sug_offset_check.setChecked(False)
    assert dialog.result_value() == (
        "global",
        SubtitleLoadingSettings(apply_sug_export_compensation=False),
    )
    dialog._sug_offset_check.setChecked(True)
    assert dialog._mode_combo.toolTip()
    assert dialog.result_value() == ("global", defaults)
    dialog.deleteLater()
    parent.deleteLater()
    qapp.processEvents()


def test_sug_software_compensation_reads_timing_module_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """补偿值来自宿主 lyrics_timing 命名空间的 export.software_compensation_ms。"""
    from krok_helper.subtitle_render.frontend import main_window as render_window

    def fake_settings(value):
        def load(name):
            assert name == "lyrics_timing"
            return value

        return load

    cases = [
        ({"export": {"software_compensation_ms": -300}}, -300),
        ({"export": {"software_compensation_ms": 240}}, 240),
        # 字段缺失 / 命名空间缺失 / 值脏 → 0（SUG 侧同款默认）。
        ({"export": {}}, 0),
        ({}, 0),
        ({"export": {"software_compensation_ms": "abc"}}, 0),
    ]
    for payload, expected in cases:
        monkeypatch.setattr(
            render_window, "read_timing_collection", fake_settings(payload)
        )
        assert render_window._sug_software_compensation_ms() == expected, payload

    def broken(name):
        raise OSError("settings unreadable")

    monkeypatch.setattr(render_window, "read_timing_collection", broken)
    assert render_window._sug_software_compensation_ms() == 0


def test_subtitle_loading_settings_round_trips_keep_singer_label_text_flag() -> None:
    from krok_helper.subtitle_render.domain.models import (
        subtitle_loading_settings_from_dict,
        subtitle_loading_settings_to_dict,
    )

    payload = subtitle_loading_settings_to_dict(
        SubtitleLoadingSettings(keep_singer_label_text=True)
    )
    assert payload["keep_singer_label_text"] is True
    assert subtitle_loading_settings_from_dict(payload) == SubtitleLoadingSettings(
        keep_singer_label_text=True
    )

    # 旧项目快照没有该字段时回落默认值「关闭」，保证升级后既有行为不变。
    legacy = dict(payload)
    legacy.pop("keep_singer_label_text")
    assert (
        subtitle_loading_settings_from_dict(legacy).keep_singer_label_text is False
    )


def test_loading_settings_dialog_edits_keep_singer_label_text(qapp):
    parent = QWidget()
    dialog = _SubtitleLoadingSettingsDialog(
        mode="global",
        effective=SubtitleLoadingSettings(keep_singer_label_text=True),
        global_defaults=SubtitleLoadingSettings(keep_singer_label_text=True),
        anchor=None,
        parent=parent,
    )

    assert dialog._keep_singer_label_check.text() == "保留歌词中【xxx】演唱者名"
    assert dialog._keep_singer_label_check.toolTip()
    assert dialog._keep_singer_label_check.isChecked()
    dialog._keep_singer_label_check.setChecked(False)
    assert dialog.result_value() == ("global", SubtitleLoadingSettings())
    dialog._keep_singer_label_check.setChecked(True)
    assert dialog.result_value() == (
        "global",
        SubtitleLoadingSettings(keep_singer_label_text=True),
    )
    dialog.deleteLater()
    parent.deleteLater()
    qapp.processEvents()


def test_layout_scope_and_animation_scope_use_narrow_refresh(qapp):
    """布局档/动画档各自窄刷新：不触发整表，且产出的单元格值与整表一致。"""
    panel = LyricsPanel()
    style = Style()
    panel.set_style(style)
    panel.set_track(_track())

    full_calls: list[int] = []
    original_full = panel._refresh_presentation
    panel._refresh_presentation = lambda *a, **k: (  # type: ignore[method-assign]
        full_calls.append(1),
        original_full(*a, **k),
    )[1]

    # 动画档（entry_anim 类型）：窄刷特效列，不整表。
    panel.set_style(replace(style, entry_anim="fade"))
    assert full_calls == []
    lyric_row = next(
        row
        for row, item in enumerate(panel._presentation_rows)
        if item.kind == "lyric"
    )
    effect_text_narrow = panel.table_widget.item(lyric_row, COL_EFFECT).text()
    assert effect_text_narrow  # 摘要非空

    # 布局档（对齐）：窄刷轨标/对齐/布局名，不整表。
    panel.set_style(replace(style, entry_anim="fade", line_alignments=["left", "right", "center"]))
    assert full_calls == []
    lane_visible = not panel.table_widget.isColumnHidden(COL_LANE)
    assert lane_visible  # 双行布局轨列可见

    # 与整表对照：强制整表后，特效摘与轨标文本一致。
    panel._refresh_presentation()
    assert (
        panel.table_widget.item(lyric_row, COL_EFFECT).text()
        == effect_text_narrow
    )

    # 布局 + 动画同时变化（如预设切换）仍走整表。
    panel.set_style(
        replace(
            style,
            entry_anim="fade",
            line_alignments=["left", "right", "center"],
            dual_line_layout=not style.dual_line_layout,
        )
    )
    assert full_calls == [1]

    panel.deleteLater()
    qapp.processEvents()
