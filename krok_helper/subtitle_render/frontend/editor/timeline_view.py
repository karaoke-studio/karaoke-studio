"""底部字幕轨道。每轨可独立选中一句，拖动下方虚线框对齐不同轨道的入退场时间。

对标 Sayatoo 轨道区：顶部时间刻度尺 + 多行轨道 T1 / T2 / T3…（T1 = 主字幕，
其余为副字幕源）+ 底部缩放滚动条。每行按歌词行渲染演唱区间色块，块内按
字符细分并**显示歌词字符**；按显示行上色并标注行位，可切换按演唱者上色；点击块定位到对应字符起始时间，
拖动刻度尺连续定位；竖线播放头与 ``TransportBar`` 对齐，播放越界时自动翻页。

比例尺：默认视口 15 秒。Ctrl+滚轮以光标为中心缩放；滚轮水平平移；底部
缩放条两端圆形把手拖动改变视口范围，拖中段平移（对标 Sayatoo 同款控件）。
Mac 触控板支持双指水平平移与捏合缩放，手势操作后暂停跟随播放头 6 秒。

音频源自动取自视频文件（``load_video`` 同时喂给 ``TransportBar``），所以这里
不做独立的"拖入音频"入口。波形图功能已弃用——不做峰值波形展示。
"""

from __future__ import annotations

from krok_helper.subtitle_render.frontend.widgets.text import bind, caption, property_text, t

from bisect import bisect_left
from dataclasses import dataclass, replace
import math
import sys
import time
from typing import Optional, Sequence

from PyQt6.QtCore import (
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QRegularExpression,
    Qt,
    pyqtSignal as Signal,
)
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QInputDevice,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QRegularExpressionValidator,
)
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QStyle,
    QStyleOption,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CardWidget,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
)

from krok_helper.qfluent_compat import hide_fluent_tooltip, show_fluent_tooltip
from krok_helper.qt_ui_font import windows_ui_font
from krok_helper.subtitle_render.engine.layout.display.section_edges import (
    apply_section_edge_animation,
    section_edge_line_flags,
)
from krok_helper.subtitle_render.engine.layout.display.signal import (
    volume_prefix_ms as _resolve_volume_prefix_ms,
    volume_prefixes,
    volume_signal_head_context,
)
from krok_helper.subtitle_render.engine.layout.display.skia_diagnostics import utopia_timing_key
from krok_helper.subtitle_render.engine.layout.display.timeline_display import (
    TimelineDisplay,
    TimelineRow,
    TimelineWipeWarning,
)
from krok_helper.subtitle_render.engine.layout.line.style import clamp_line_animation_durations
# Legacy fallback while Skia has not measured the track; goes with the old renderers.
from krok_helper.subtitle_render.engine.timing.timeline import source_char_intervals
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.domain.effect_catalog import effect_label
from krok_helper.subtitle_render.domain.timing import (
    RubyAnnotation,
    TimingLine,
    TimingTrack,
    timing_line_start_ms,
)
from krok_helper.subtitle_render.domain.models import (
    Style,
    style_with_line_animation,
    style_for_track,
)

_LABEL_GUTTER_W = 72
"""左侧轨道名列宽（"T1 主字幕"）。"""

_RULER_H = 20
"""顶部时间刻度尺高度。"""

_ZOOMBAR_H = 18
"""底部缩放滚动条区高度。"""

_HANDLE_STRIP_H = 16
"""每条轨道下方的句子显示/隐藏时间把手条高度。"""

_HANDLE_MIN_W = 12
"""虚线把手的最小鼠标命中宽度（像素）；不改变实际绘制宽度。"""

_HANDLE_SNAP_PX = 7
"""按视口像素吸附，与标题时间条一致。"""

_VOLUME_EDGE_HIT_PX = 6.0
"""音量柱块左边缘的鼠标命中半径（像素）。"""

_VOLUME_DURATION_MAX_MS = 60_000
"""逐行音量柱倒数时长上限（毫秒），与全局「持续时间」控件一致。"""

_MARGIN_MS_MAX = 5_999_990
"""余量输入上限（毫秒），约 100 分钟；与解析器的钳制上限一致。"""

_MARGIN_INPUT_PATTERN = r"^\d{0,7}(:\d{0,2}(\.\d{0,3})?|\.\d{0,3})?$"
"""余量输入校验：纯整数（余量毫秒）/ 时间写法（期望的上屏或消失时刻）。"""

_LANE_MIN_H = 20
_LANE_MAX_H = 44
_ROW_BADGE_H = 17
# Fixed row identities across every layout; singer colors remain independent.
_ROW_HUES = (
    210 / 360, 150 / 360, 32 / 360, 275 / 360,
    185 / 360, 345 / 360, 65 / 360, 240 / 360,
)
_LANE_GAP = 4
_LANE_EXTRA_H = _ROW_BADGE_H + _HANDLE_STRIP_H + _LANE_GAP
_MIN_HEIGHT = 120
_PAD_X = 12
_FALLBACK_CHAR_MS = 1000
"""行缺 ``end_ms`` 时最后一个字符的兜底时长，与 ``timeline._line_end_ms`` 一致。"""

_DEFAULT_VIEW_SPAN_MS = 15_000
"""默认比例尺：一屏 15 秒。"""

_MIN_VIEW_SPAN_MS = 2_000
"""最大放大：一屏 2 秒。"""

_TICK_LADDER_MS = (1_000, 2_000, 5_000, 10_000, 15_000, 30_000, 60_000, 120_000, 300_000)
"""刻度主格挡位，按缩放自适应选择。"""

@dataclass(frozen=True)
class CharCell:
    """块内单个字符的时间区间。"""

    text: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class LineBlock:
    """一行歌词的演唱区间色块。"""

    line_index: int
    start_ms: int
    end_ms: int
    singer_id: Optional[int]
    singer_label: Optional[str]
    text: str
    cells: tuple[CharCell, ...]
    wipe_reverse: bool = False
    """该行是否反向走字（源逆序检测或手动覆盖）；块上画向左箭头标记。"""
    volume_head: object = None
    """音量柱特效挂载行覆盖（None/True/False）；块右下画方点标记。"""
    lit_head: object = None
    """指示灯特效挂载行覆盖（None/True/False）；块右下画圆点标记。"""
    display_row: TimelineRow | None = None
    wipe_warning: TimelineWipeWarning | None = None
    volume_cell: CharCell | None = None
    visible_start_ms: int | None = None


@dataclass(frozen=True)
class Lane:
    """一条轨道（一个字幕源）。"""

    name: str
    blocks: tuple[LineBlock, ...]
    # 随轨道块一起更新，悬停时无需反复解析整条轨道的分页。
    section_heads: frozenset[int] = frozenset()
    section_tails: frozenset[int] = frozenset()

    def block_for_line(self, line_index: int) -> LineBlock | None:
        """句块按源行号递增，跳过空行。播放重绘和拖动时无需逐轨扫描全部歌词。"""
        index = bisect_left(self.blocks, line_index, key=lambda block: block.line_index)
        if index < len(self.blocks) and self.blocks[index].line_index == line_index:
            return self.blocks[index]
        return None


def _raw_char_cells(
    line: TimingLine, end_ms: int, time_offset_ms: int = 0
) -> list[CharCell]:
    return [
        CharCell(char.text, start_ms + time_offset_ms, cell_end_ms + time_offset_ms)
        for char, (start_ms, cell_end_ms) in zip(
            line.chars,
            source_char_intervals(line, end_ms),
        )
    ]


def _measured_utopia_char_cells(
    line: TimingLine,
    end_ms: int,
    entry: tuple | None,
    time_offset_ms: int = 0,
) -> list[CharCell] | None:
    """Cells from the renderer's measured Utopia windows, if still current."""
    if entry is None:
        return None
    key, windows = entry
    if key != utopia_timing_key(line) or len(windows) != len(line.chars):
        return None
    return [
        CharCell(char.text, start_ms + time_offset_ms, cell_end_ms + time_offset_ms)
        for char, (start_ms, cell_end_ms) in zip(
            line.chars,
            (
                window or raw
                for window, raw in zip(windows, source_char_intervals(line, end_ms))
            ),
        )
    ]


def _line_block(
    line: TimingLine,
    line_index: int,
    style: Style | None = None,
    rubies: Sequence[RubyAnnotation] = (),
    time_offset_ms: int = 0,
    utopia_windows: dict[int, tuple] | None = None,
    volume_prefix_ms: int = 0,
    is_volume_host: bool = False,
) -> Optional[LineBlock]:
    """``utopia_windows`` holds the Utopia cell windows Skia measured; without
    them the block keeps the source intervals."""
    if line.is_blank or not line.chars:
        return None
    end_ms = (
        line.end_ms
        if line.end_ms is not None
        else line.chars[-1].start_ms + _FALLBACK_CHAR_MS
    )
    cells = (
        _measured_utopia_char_cells(
            line, end_ms, utopia_windows.get(line_index), time_offset_ms
        )
        if utopia_windows is not None
        else None
    )
    cells = cells or _raw_char_cells(line, end_ms, time_offset_ms)
    volume_cell = None
    if volume_prefix_ms > 0:
        end = timing_line_start_ms(line) + time_offset_ms
        start = max(0, end - volume_prefix_ms)
        if start < end:
            volume_cell = CharCell("", start, end)
    elif is_volume_host and getattr(line, "volume_duration_override_ms", None) == 0:
        end = timing_line_start_ms(line) + time_offset_ms
        volume_cell = CharCell("", end, end)
    return LineBlock(
        volume_cell=volume_cell,
        line_index=line_index,
        start_ms=min(volume_cell.start_ms, cells[0].start_ms) if volume_cell else cells[0].start_ms,
        # 本地 end_ms 仍是源坐标，cells 已含偏移；两侧统一到 display。
        end_ms=max(end_ms + time_offset_ms, cells[-1].end_ms),

        singer_id=line.singer_id,
        singer_label=line.singer_label,
        text="".join(ch.text for ch in line.chars),
        cells=tuple(cells),
        wipe_reverse=bool(line.wipe_reverse),
        volume_head=line.volume_head_override,
        lit_head=line.lit_head_override,
    )


def build_lanes(
    tracks: Sequence[tuple[str, TimingTrack]],
    style: Style | None = None,
    time_offset_ms: int = 0,
    utopia_windows: Sequence[dict[int, tuple] | None] = (),
) -> tuple[Lane, ...]:
    """把（源名，track）列表转成轨道块结构。

    ``time_offset_ms``：块/字符时刻整体平移（前黑展示层偏移），用于按
    成片 display 坐标显示；写回轨道数据时由视图侧减回。
    ``utopia_windows``：逐轨的渲染器实测 Utopia 字窗（见
    ``TimelineDisplay.utopia_windows``），缺省时按源字时间。
    """
    lanes: list[Lane] = []
    for track_index, (name, track) in enumerate(tracks):
        measured = (
            utopia_windows[track_index] if track_index < len(utopia_windows) else None
        )
        track_style = style_for_track(style, track) if style is not None else None
        prefixes = volume_prefixes(track, track_style) if track_style is not None else {}
        volume_heads = (
            volume_signal_head_context(track, track_style) or frozenset()
            if track_style is not None
            else frozenset()
        )
        blocks = []
        for index, line in enumerate(track.lines):
            block = _line_block(
                line,
                index,
                style,
                track.rubies,
                time_offset_ms,
                measured,
                prefixes.get(index, 0),
                is_volume_host=index in volume_heads,
            )
            if block is not None:
                blocks.append(block)
        edges = section_edge_line_flags(track, track_style) if track_style is not None else None
        heads, tails = edges or (frozenset(), frozenset())
        lanes.append(Lane(name=name, blocks=tuple(blocks), section_heads=heads, section_tails=tails))
    return tuple(lanes)


def _lanes_end_ms(lanes: Sequence[Lane]) -> int:
    return max(
        (block.end_ms for lane in lanes for block in lane.blocks),
        default=0,
    )


def _singer_hue(singer_id: Optional[int]) -> Optional[float]:
    if singer_id is None:
        return None
    return (0.58 + singer_id * 0.618033988749895) % 1.0


class TrackTimelineView(QWidget):
    """字幕轨道视图：刻度尺 + 多轨字符块 + 缩放条；静态内容画进缓存 pixmap。"""

    seekRequested = Signal(int)
    """用户点击 / 拖动轨道请求跳转（毫秒）。"""

    lineSelected = Signal(int, int)
    """用户点击选中某句：``(轨道序号, ``track.lines`` 行索引)``。

    轨道序号即字幕源序号（0 = 主字幕）；宿主收到后联动歌词列表切源、
    选中并滚动到对应行。"""

    displayWindowEdited = Signal(int, int, object, object)
    """用户拖动把手完成了一次显示/隐藏时间编辑：
    ``(轨道序号, 行索引, 旧 (上屏覆盖, 消失覆盖), 新 (上屏覆盖, 消失覆盖))``。
    新值已直接写在 ``TimingLine`` 上；宿主收到后刷新预览、标脏，并用
    旧值入撤销栈（Ctrl+Z）。拖动无实际变化时不发。"""

    wipeReverseEdited = Signal(int, int, object, object)
    """用户右键切换某句反向走字：
    ``(轨道序号, 行索引, 旧 (手动覆盖, 生效值), 新 (手动覆盖, 生效值))``。
    新值已直接写在 ``TimingLine`` 上（含 ``wipe_reverse_override`` 手动覆盖
    字段）；宿主收到后刷新预览、标脏，并用旧值入撤销栈（Ctrl+Z）。"""

    volumeHostEdited = Signal(int, int, object, object)
    """用户右键设置音量柱特效挂载行覆盖：
    ``(轨道序号, 行索引, 旧覆盖 None/True/False, 新覆盖)``。新值已写在
    ``volume_head_override`` 上；宿主入撤销栈并按行级标记刷新。"""
    volumeDurationEdited = Signal(int, int, object, object)
    """用户拖动或双击音量柱块修改逐行倒数时长覆盖：
    ``(轨道序号, 行索引, 旧覆盖 int|None, 新覆盖 int|None)``。新值已写在
    ``volume_duration_override_ms`` 上；宿主入撤销栈并刷新预览。"""
    litHostEdited = Signal(int, int, object, object)
    """用户右键设置指示灯特效挂载行覆盖：语义同 ``volumeHostEdited``。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("TrackTimelineView")
        self.setMinimumHeight(_MIN_HEIGHT)
        self.setMouseTracking(True)
        self._lanes: tuple[Lane, ...] = ()
        self._duration_lanes = self._lanes
        self._lanes_end = 0
        self._track_names: list[str] = []
        self._track_refs: list[TimingTrack] = []
        """与 ``_lanes`` 对齐的 TimingTrack 引用，把手拖动直接写覆盖字段。"""
        # 逐轨的渲染器实测 Utopia 字窗；None 表示由视图本地推算。
        self._utopia_windows: list[dict[int, tuple] | None] = []
        self._windows: list[dict[int, tuple[int, int]]] = []
        """宿主推送的显示窗口：每轨 ``行索引 → (上屏, 消失)``（含全局提前/延迟）。"""
        self._display_rows: list[dict[int, TimelineRow]] = []
        self._wipe_warnings: list[dict[int, TimelineWipeWarning]] = []
        self._color_mode = "row"
        self._style = Style()
        self._selected_lines: dict[int, int] = {}
        """各轨选中的源行索引，最近操作的轨道排在最后。"""
        self._snap_guide: tuple[int, int] | None = None
        """拖动吸附时的参照轨道和成片时刻（毫秒）。"""
        self._duration_ms = 0
        self._time_ms = 0
        self._view_start_ms = 0.0
        self._view_span_ms = float(_DEFAULT_VIEW_SPAN_MS)
        self._desired_span_ms = float(_DEFAULT_VIEW_SPAN_MS)
        """用户期望的比例尺；生效值随总时长夹取（时长后到位时恢复期望值）。"""
        self._drag: Optional[tuple] = None
        self._scroll_axis: Optional[str] = None
        self._scroll_active = False
        self._pinch_active = False
        self._manual_view_until = 0.0
        # 前黑展示层偏移：0 = 源坐标直显。
        self._timing_display_offset_ms: int = 0
        """进行中的拖动：("scrub",) / ("pan", 抓取点相对视口起点的毫秒差) /
        ("lead|tail", 轨道, 句块, 旧覆盖, 拖动起点毫秒) / ("zoom_left",) /
        ("zoom_right",)。拖动期间暂停播放头自动翻页。"""
        self._margin_editor: Optional[CardWidget] = None
        self._margin_edit: Optional[LineEdit] = None
        self._margin_label: Optional[BodyLabel] = None
        self._margin_reset_btn: Optional[PushButton] = None
        self._margin_editor_context: Optional[tuple[int, LineBlock, str, object]] = None
        self._lanes_pixmap: Optional[QPixmap] = None
        self._pixmap_key: Optional[tuple] = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if sys.platform == "darwin":
            bind(self.setToolTip, "双指左右移动时间轴，捏合缩放；手动操作后暂停跟随播放头 6 秒。")
        # 裸 QWidget 不设此属性时 QSS 背景/边框不会绘制
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # themed 回调在主题切换时重设 QSS → 顺带触发重绘；缓存 key 含主题色所以会失效重画
        themed(
            self,
            lambda: (
                f"#TrackTimelineView {{ background: {palette().panel_bg}; "
                f"border: 1px solid {palette().card_border}; {palette().raised_edge_qss} "
                f"border-radius: 8px; }}"
            ),
        )

    # ------------------------------------------------------------------ API

    def set_tracks(self, tracks: Sequence[tuple[str, TimingTrack]]) -> None:
        """设置全部字幕源：``[(源名, TimingTrack), ...]``，空列表回空态。

        重置视口到开头、比例尺回默认 15 秒，并清除句子选中态。
        """
        self._utopia_windows = []
        self._lanes = build_lanes(
            tracks, self._style, time_offset_ms=self._timing_display_offset_ms
        )
        self._track_names = [name for name, _track in tracks]
        self._track_refs = [track for _name, track in tracks]
        self._windows = []
        self._display_rows = []
        self._wipe_warnings = []
        self._selected_lines.clear()
        self._drag = None
        self._snap_guide = None
        # 行位标签、歌词和虚线框各占一行，缩到最小时也不能压到下一轨或缩放条。
        lanes_h = len(self._lanes) * (_LANE_MIN_H + _LANE_EXTRA_H) - _LANE_GAP
        self.setMinimumHeight(max(_MIN_HEIGHT, _RULER_H + 4 + lanes_h + _ZOOMBAR_H))
        self._hide_margin_editor()
        self._view_start_ms = 0.0
        self._desired_span_ms = float(_DEFAULT_VIEW_SPAN_MS)
        self._reset_navigation()
        self._clamp_view()
        self._lanes_pixmap = None
        self.update()

    def set_display_windows(
        self, windows: Sequence[dict[int, tuple[int, int]] | TimelineDisplay]
    ) -> None:
        """安装源坐标窗口及可选行位；兼容只推送显示窗口的调用者。"""
        utopia_windows = [
            item.utopia_windows if isinstance(item, TimelineDisplay) else None
            for item in windows
        ]
        if utopia_windows != self._utopia_windows:
            # Cells follow what the renderer measured; rebuild blocks first so
            # the rows below land on the new lanes.
            self._utopia_windows = utopia_windows
            if self._track_refs:
                self._lanes = build_lanes(
                    list(zip(self._track_names, self._track_refs)),
                    self._style,
                    self._timing_display_offset_ms,
                    self._utopia_windows,
                )
                self._lanes_pixmap = None
        self._display_rows = [
            item.rows if isinstance(item, TimelineDisplay) else {} for item in windows
        ]
        self._wipe_warnings = [
            item.wipe_warnings if isinstance(item, TimelineDisplay) else {}
            for item in windows
        ]
        offset = self._timing_display_offset_ms
        self._windows = [
            {
                index: (show + offset, hide + offset)
                for index, (show, hide) in (
                    item.windows if isinstance(item, TimelineDisplay) else item
                ).items()
            }
            for item in windows
        ]
        self._apply_display_rows()
        self.update()

    def _apply_display_rows(self) -> None:
        lanes = []
        offset = self._timing_display_offset_ms
        for index, lane in enumerate(self._lanes):
            rows = self._display_rows[index] if index < len(self._display_rows) else {}
            warnings = self._wipe_warnings[index] if index < len(self._wipe_warnings) else {}
            blocks = []
            for block in lane.blocks:
                warning = warnings.get(block.line_index)
                if warning is not None:
                    warning = replace(
                        warning,
                        start_ms=warning.start_ms + offset,
                        end_ms=warning.end_ms + offset,
                        exit_start_ms=warning.exit_start_ms + offset,
                        hide_ms=warning.hide_ms + offset,
                    )
                window = self._windows[index].get(block.line_index) if index < len(self._windows) else None
                blocks.append(replace(
                    block, display_row=rows.get(block.line_index), wipe_warning=warning,
                    visible_start_ms=window[0] if window and block.volume_cell else None,
                ))
            lanes.append(replace(lane, blocks=tuple(blocks)))
        self._lanes = tuple(lanes)
        self._lanes_pixmap = None

    def set_color_mode(self, mode: str) -> None:
        """Change visualization only; row labels remain visible in both modes."""
        if mode not in ("row", "singer"):
            raise ValueError(mode)
        if self._color_mode != mode:
            self._color_mode = mode
            self._lanes_pixmap = None
            self.update()

    def _block_hue(self, block: LineBlock) -> float:
        if self._color_mode == "row" and block.display_row is not None:
            return _ROW_HUES[block.display_row.row % len(_ROW_HUES)]
        if self._color_mode == "singer":
            hue = _singer_hue(block.singer_id)
            if hue is not None:
                return hue
        return max(QColor(palette().accent_primary).hueF(), 0.0)

    def snapshot_lane_inputs(self):
        """导出轨道块重建的纯输入 ``((源名, track)..., 样式)``。

        供前黑/后黑联动的后台线程计算（worker 只读这些对象，不碰控件）。
        """
        return (
            tuple(zip(self._track_names, self._track_refs)),
            self._style,
        )

    def source_display_windows(self) -> list[dict[int, tuple[int, int]]]:
        """各轨每行从入场开始到退场结束的时间（轨道源坐标），顺序与轨道一致。"""
        offset = self._timing_display_offset_ms
        return [
            {index: (show - offset, hide - offset) for index, (show, hide) in item.items()}
            for item in self._windows
        ]

    def set_timing_display_offset(self, offset_ms: int, *, lanes=None) -> None:
        """前黑展示层偏移：块/窗口/输入一律按成片 display 坐标呈现。

        写回轨道数据（把手拖动、余量编辑）时自动减回源坐标。
        ``lanes`` 传入后台线程按新偏移预算好的轨道块时直接安装（免 GUI
        线程重算）；``None`` 或与当前轨道数不符时在本线程重建。
        """
        offset = max(int(offset_ms or 0), 0)
        previous = self._timing_display_offset_ms
        if offset == previous and lanes is None:
            return
        self._timing_display_offset_ms = offset
        # 已缓存的窗口此前按 previous 平移过，改按差值平移到新偏移。
        delta = offset - previous
        self._windows = [
            {
                index: (show + delta, hide + delta)
                for index, (show, hide) in item.items()
            }
            for item in self._windows
        ]
        if lanes is not None and len(tuple(lanes)) == len(self._track_refs):
            self._lanes = tuple(lanes)
            self._apply_display_rows()
        else:
            self._rebuild_lanes()
        self._lanes_pixmap = None
        self._clamp_view()
        self.update()

    def set_style(self, style: Style) -> None:
        """设置用于解析逐行有效入退场特效的当前样式。"""
        if style == self._style:
            return
        self._style = style
        # Per-line overrides can enable Utopia even when the global style does
        # not. Rebuild until the fast path accounts for every effective line.
        self._rebuild_lanes()
        self.update()

    def refresh_tracks(self) -> None:
        """track 行数据被外部改动（撤销/重做等）后原地重建块快照。

        与 ``set_tracks`` 不同：保留视口位置、比例尺与句子选中态。"""
        self._rebuild_lanes()
        self.update()

    def _rebuild_lanes(self) -> None:
        """按当前 track 引用与样式重建轨道块快照（不动视口与选中态）。"""
        if not self._track_refs:
            return
        self._lanes = build_lanes(
            list(zip(self._track_names, self._track_refs)),
            self._style,
            self._timing_display_offset_ms,
            self._utopia_windows,
        )
        self._apply_display_rows()
        self._lanes_pixmap = None

    def set_duration(self, ms: int) -> None:
        self._duration_ms = max(int(ms), 0)
        self._clamp_view()
        self._lanes_pixmap = None
        self.update()

    def set_time(self, ms: int) -> None:
        ms = max(int(ms), 0)
        if ms == self._time_ms:
            return
        previous, self._time_ms = self._time_ms, ms
        if not self._lanes or self._follow_playhead(ms):
            # _set_view already scheduled a full repaint when the viewport moved.
            return
        # Only the two playhead strips change within a stationary viewport.
        # Include the 10px pointer and its antialiased edges at fractional DPI.
        duration = self._timeline_duration_ms()
        for position in (previous, ms):
            x = self._x_for_ms(min(position, duration))
            if self._plot_left() <= x <= self.width() - _PAD_X:
                self.update(round(x) - 7, 0, 15, self.height())

    def select_line(self, lane_index: int, line_index: int) -> bool:
        """宿主联动入口：选中某句并把句块带回视口（不发 ``lineSelected``）。

        与歌词列表 ``select_row`` 对称的被动选中。块连同显示窗口把手已
        完整可见时不动视口，否则把块居中；正在拖动把手 / 编辑余量时不抢
        状态。找不到对应块（空行 / 越界轨道）返回 False。
        """
        if not 0 <= lane_index < len(self._lanes) or self._drag is not None:
            return False
        block = self._lanes[lane_index].block_for_line(line_index)
        if block is None:
            return False
        self._select_block(lane_index, block)
        self._hide_margin_editor()
        show_ms, hide_ms = self._selected_window(lane_index, block)
        start, span = self._view_start_ms, self._view_span_ms
        if show_ms < start or hide_ms > start + span:
            center = (block.start_ms + block.end_ms) / 2
            self._set_view(center - span / 2, span)
        self.update()
        return True

    @property
    def view_start_ms(self) -> float:
        return self._view_start_ms

    @property
    def view_span_ms(self) -> float:
        return self._view_span_ms

    # ------------------------------------------------------------ viewport

    def _timeline_duration_ms(self) -> int:
        # Lanes and their blocks are immutable. Scan their end times just
        # once per replacement, never on every playback tick.
        if self._duration_lanes is not self._lanes:
            self._lanes_end = _lanes_end_ms(self._lanes)
            self._duration_lanes = self._lanes
        return max(self._duration_ms, self._lanes_end, 1)

    def _clamp_view(self) -> None:
        total = float(self._timeline_duration_ms())
        span = min(
            max(self._desired_span_ms, float(_MIN_VIEW_SPAN_MS)),
            max(total, float(_MIN_VIEW_SPAN_MS)),
        )
        start = min(max(self._view_start_ms, 0.0), max(total - span, 0.0))
        self._view_span_ms = span
        self._view_start_ms = start

    def _set_view(self, start_ms: float, span_ms: float) -> None:
        self._view_start_ms = start_ms
        self._desired_span_ms = span_ms
        self._clamp_view()
        self.update()

    def _pan_by(self, delta_ms: float) -> None:
        self._set_view(self._view_start_ms + delta_ms, self._view_span_ms)

    def _zoom_about(self, anchor_ms: float, factor: float) -> None:
        """以 ``anchor_ms`` 为不动点缩放视口（factor < 1 放大）。"""
        old_span = self._view_span_ms
        new_span = min(
            max(old_span * factor, float(_MIN_VIEW_SPAN_MS)),
            float(max(self._timeline_duration_ms(), _MIN_VIEW_SPAN_MS)),
        )
        ratio = (anchor_ms - self._view_start_ms) / old_span
        self._set_view(anchor_ms - ratio * new_span, new_span)

    def _follow_playhead(self, ms: int) -> bool:
        """播放头越出视口时自动翻页（拖动中不打架）。"""
        if not self._lanes or self._drag is not None:
            return False
        if (self._pinch_active or self._scroll_active
                or time.monotonic() < self._manual_view_until):
            return False
        start, span = self._view_start_ms, self._view_span_ms
        if start <= ms <= start + span:
            return False
        # 前跳翻新页：播放头落在新页 10% 处；回跳同理
        self._set_view(ms - span * 0.1, span)
        return True

    # ------------------------------------------------------------ geometry

    def _plot_left(self) -> int:
        return _LABEL_GUTTER_W

    def _plot_width(self) -> int:
        return max(self.width() - _LABEL_GUTTER_W - _PAD_X, 1)

    def _x_for_ms(self, ms: float) -> float:
        return (
            self._plot_left()
            + (ms - self._view_start_ms) / self._view_span_ms * self._plot_width()
        )

    def _ms_for_x(self, x: float) -> int:
        ratio = (x - self._plot_left()) / self._plot_width()
        ms = round(self._view_start_ms + ratio * self._view_span_ms)
        return max(0, min(int(ms), self._timeline_duration_ms()))

    def _ruler_rect(self) -> QRectF:
        return QRectF(
            float(self._plot_left()), 0.0, float(self._plot_width()), float(_RULER_H)
        )

    def _zoombar_rect(self) -> QRectF:
        return QRectF(
            float(self._plot_left()),
            float(self.height() - _ZOOMBAR_H),
            float(self._plot_width()),
            float(_ZOOMBAR_H),
        )

    def _zoombar_x_for_ms(self, ms: float) -> float:
        return self._plot_left() + ms / self._timeline_duration_ms() * self._plot_width()

    def _zoombar_ms_for_x(self, x: float) -> float:
        ratio = (x - self._plot_left()) / self._plot_width()
        return max(0.0, min(ratio, 1.0)) * self._timeline_duration_ms()

    def _zoombar_thumb_span(self) -> tuple[float, float]:
        """缩放条滑块的 (x0, x1)。"""
        x0 = self._zoombar_x_for_ms(self._view_start_ms)
        x1 = self._zoombar_x_for_ms(self._view_start_ms + self._view_span_ms)
        return x0, min(x1, self._plot_left() + self._plot_width())

    def _lane_geometry(self) -> list[tuple[Lane, QRectF]]:
        """每条轨道的内容区矩形（不含左侧名称列）。"""
        return [(lane, self._lane_rect(i)) for i, lane in enumerate(self._lanes)]

    def _lane_rect(self, lane_index: int) -> QRectF:
        count = len(self._lanes)
        area_top = _RULER_H + 2
        available = self.height() - _ZOOMBAR_H - 2 - area_top
        lane_h = (available + _LANE_GAP) // count - _LANE_EXTRA_H
        lane_h = max(_LANE_MIN_H, min(_LANE_MAX_H, lane_h))
        step = lane_h + _LANE_EXTRA_H
        total_h = count * step - _LANE_GAP
        y = area_top + max(0, available - total_h) / 2 + _ROW_BADGE_H + lane_index * step
        return QRectF(self._plot_left(), y, self._plot_width(), lane_h)

    def _volume_visible_span(
        self, lane_index: int, block: LineBlock
    ) -> Optional[tuple[int, int]]:
        """Return the visible ``(start_ms, end_ms)`` of ``block``'s volume bar."""
        volume = block.volume_cell
        if volume is None:
            return None
        show_ms: Optional[int] = None
        if lane_index < len(self._windows):
            window = self._windows[lane_index].get(block.line_index)
            if window is not None:
                show_ms = window[0]
        if show_ms is None:
            show_ms = block.visible_start_ms
        if show_ms is None:
            show_ms = volume.start_ms
        vis_start = max(volume.start_ms, min(int(show_ms), volume.end_ms))
        return vis_start, volume.end_ms

    @staticmethod
    def _hit_lyric_block(
        lane: Lane, ms: int
    ) -> tuple[Optional[LineBlock], Optional[CharCell]]:
        for block in reversed(lane.blocks):
            body_start = _block_body_start_ms(block)
            if body_start <= ms < block.end_ms:
                for cell in block.cells:
                    if cell.start_ms <= ms < cell.end_ms:
                        return block, cell
                return block, None
        return None, None

    def _hit_volume_edge(self, pos: QPointF) -> Optional[tuple[int, LineBlock]]:
        """Hit-test the draggable left edge of any volume bar (characters win)."""
        for lane_index, (lane, rect) in enumerate(self._lane_geometry()):
            if not (rect.top() <= pos.y() <= rect.bottom()):
                continue
            if pos.x() < rect.left():
                return None
            ms = self._ms_for_x(pos.x())
            if self._hit_lyric_block(lane, ms)[0] is not None:
                return None
            blocks = list(reversed(lane.blocks))
            selected_line = self._selected_lines.get(lane_index)
            if selected_line is not None:
                blocks.sort(key=lambda item: item.line_index != selected_line)
            for block in blocks:
                span = self._volume_visible_span(lane_index, block)
                if span is None:
                    continue
                vis_start, vis_end = span
                edge_x = self._x_for_ms(vis_start)
                right_x = self._x_for_ms(vis_end)
                hit_left = edge_x - _VOLUME_EDGE_HIT_PX
                hit_right = min(edge_x + _VOLUME_EDGE_HIT_PX, right_x)
                if vis_start < vis_end:
                    if hit_left <= pos.x() <= hit_right:
                        return lane_index, block
                elif hit_left <= pos.x() < right_x:
                    return lane_index, block
            return None
        return None

    def _hit_volume_bar(
        self, pos: QPointF
    ) -> Optional[tuple[int, LineBlock, QRectF]]:
        """Hit-test a volume bar body or collapsed left edge for double-click editing."""
        lane_index, block, cell = self._hit_test(pos.x(), pos.y())
        if (
            lane_index is not None
            and block is not None
            and block.volume_cell is not None
            and cell is block.volume_cell
        ):
            span = self._volume_visible_span(lane_index, block)
            if span is not None:
                _lane, rect = self._lane_geometry()[lane_index]
                left = self._x_for_ms(span[0])
                right = self._x_for_ms(span[1])
                return (
                    lane_index,
                    block,
                    QRectF(left, rect.top() + 2, max(right - left, 2.0), rect.height() - 4),
                )
        edge = self._hit_volume_edge(pos)
        if edge is not None:
            lane_index, block = edge
            span = self._volume_visible_span(lane_index, block)
            if span is not None:
                _lane, rect = self._lane_geometry()[lane_index]
                left = self._x_for_ms(span[0])
                right = self._x_for_ms(span[1])
                return (
                    lane_index,
                    block,
                    QRectF(left, rect.top() + 2, max(right - left, 2.0), rect.height() - 4),
                )
        return None

    def _hit_test(
        self, x: float, y: float
    ) -> tuple[Optional[int], Optional[LineBlock], Optional[CharCell]]:
        for lane_index, (lane, rect) in enumerate(self._lane_geometry()):
            if rect.top() - _ROW_BADGE_H <= y < rect.top():
                for block in reversed(lane.blocks):
                    badge = self._row_badge_rect(block, rect)
                    if badge is not None and badge.contains(QPointF(x, y)):
                        return lane_index, block, None
                return lane_index, None, None
            if not rect.top() <= y <= rect.bottom():
                if self._handle_strip_rect(lane_index).contains(QPointF(x, y)):
                    return lane_index, None, None
                continue
            if x < rect.left():
                return lane_index, None, None
            ms = self._ms_for_x(x)
            # Pass 1: lyric characters and lyric bodies always win over volume bars.
            hit_block, hit_cell = self._hit_lyric_block(lane, ms)
            if hit_block is not None:
                return lane_index, hit_block, hit_cell
            # Pass 2: visible portion of volume bars.
            for block in reversed(lane.blocks):
                span = self._volume_visible_span(lane_index, block)
                if span is not None and span[0] < span[1] and span[0] <= ms < span[1]:
                    return lane_index, block, block.volume_cell
            return lane_index, None, None
        return None, None, None

    # ----------------------------------------------------------- selection

    @property
    def _selected(self) -> tuple[int, int] | None:
        """当前活动句，其他轨道保留各自的选中句。"""
        return next(reversed(self._selected_lines.items()), None)

    def _select_block(self, lane_index: int, block: LineBlock) -> None:
        self._selected_lines.pop(lane_index, None)
        self._selected_lines[lane_index] = block.line_index

    def _selected_window(self, lane_index: int, block: LineBlock) -> tuple[int, int]:
        """选中句的显示窗口；宿主还没推送时退化为演唱区间（零余量）。"""
        if lane_index < len(self._windows):
            window = self._windows[lane_index].get(block.line_index)
            if window is not None:
                return window
        return block.start_ms, block.end_ms

    def _handle_strip_rect(self, lane_index: int) -> QRectF:
        if len(self._lanes) == 1:
            top = self.height() - _ZOOMBAR_H - _HANDLE_STRIP_H
        else:
            top = self._lane_rect(lane_index).bottom() + 2
        return QRectF(
            float(self._plot_left()),
            top,
            float(self._plot_width()),
            float(_HANDLE_STRIP_H),
        )

    def _handle_rects(
        self, lane_index: int | None = None
    ) -> Optional[tuple[Optional[QRectF], QRectF, int, LineBlock]]:
        """选中句的两个虚线把手矩形 (左=上屏余量或 None, 右=消失余量, 轨道序号, 块)。"""
        if lane_index is None:
            lane_index = next(reversed(self._selected_lines), None)
        if lane_index is None or lane_index not in self._selected_lines:
            return None
        line_index = self._selected_lines[lane_index]
        block = self._lanes[lane_index].block_for_line(line_index)
        if block is None:
            return None
        show_ms, hide_ms = self._selected_window(lane_index, block)
        strip = self._handle_strip_rect(lane_index)
        top = strip.top() + 2
        height = strip.height() - 4

        if (
            block.volume_cell is not None
            and block.volume_cell.start_ms < block.volume_cell.end_ms
            and show_ms >= block.volume_cell.start_ms
        ):
            # 上屏落在倒数内（或恰好倒数起点）时隐藏入场把手，由音量柱左边缘承担调整。
            left_rect: Optional[QRectF] = None
        else:
            left_x0 = self._x_for_ms(show_ms)
            left_x1 = max(left_x0, self._x_for_ms(block.start_ms))
            left_rect = QRectF(left_x0, top, left_x1 - left_x0, height)
        right_x0 = self._x_for_ms(block.end_ms)
        right_x1 = self._x_for_ms(hide_ms)
        return (
            left_rect,
            QRectF(right_x0, top, right_x1 - right_x0, height),
            lane_index,
            block,
        )

    @staticmethod
    def _handle_hit_rect(rect: QRectF, *, entry: bool) -> QRectF:
        """Return a forgiving hit target without falsifying the painted time span."""

        hit = QRectF(rect)
        if hit.width() < _HANDLE_MIN_W:
            if entry:
                hit.setLeft(hit.right() - _HANDLE_MIN_W)
            else:
                hit.setRight(hit.left() + _HANDLE_MIN_W)
        return hit.adjusted(-3, -3, 3, 3)

    def _hit_handle(self, pos: QPointF) -> tuple[int, LineBlock, bool, QRectF] | None:
        """悬停、拖动和双击共用同一命中规则，扩展热区不跨轨道。"""
        for lane_index in self._selected_lines:
            if not self._handle_strip_rect(lane_index).contains(pos):
                continue
            handles = self._handle_rects(lane_index)
            if handles is None:
                continue
            left, right, _, block = handles
            for entry, rect in ((True, left), (False, right)):
                if rect is not None and self._handle_hit_rect(rect, entry=entry).contains(pos):
                    return lane_index, block, entry, rect
        return None

    def _snap_target(
        self, lane_index: int, x: float, *, entry: bool, earliest: int, latest: int
    ) -> tuple[int, int] | None:
        """在其他轨所选句的同侧外边界中，取视口内最近且能实际写入的时刻。"""
        nearest = _HANDLE_SNAP_PX
        result = None
        for other, line_index in self._selected_lines.items():
            if other == lane_index or other >= len(self._windows):
                continue
            window = self._windows[other].get(line_index)
            if window is None:
                continue  # 后台排版尚未推送时，不吸附到临时的演唱区间。
            target = window[0] if entry else window[1]
            if not earliest <= target <= latest:
                continue
            target_x = self._x_for_ms(target)
            distance = abs(target_x - x)
            if distance > nearest or not self._plot_left() <= target_x <= self.width() - _PAD_X:
                continue
            handles = self._handle_rects(other)
            if handles is None or (entry and handles[0] is None):
                continue  # 倒数音量柱可能隐藏入场把手。
            nearest = distance
            result = (other, target)
        return result

    def _apply_margin_drag(
        self, lane_index: int, block: LineBlock, x: float, *, entry: bool, snap: bool
    ) -> None:
        """入场不晚于开始走字，退场不早于走字结束。"""
        if entry:
            earliest = self._timing_display_offset_ms
            latest = block.volume_cell.end_ms if block.volume_cell else block.start_ms
        else:
            earliest, latest = block.end_ms, self._timeline_duration_ms()
        self._snap_guide = None
        if snap:
            self._snap_guide = self._snap_target(
                lane_index, x, entry=entry, earliest=earliest, latest=latest
            )
        if self._snap_guide is not None:
            ms = self._snap_guide[1]
        else:
            ms = max(earliest, min(self._ms_for_x(x), latest))
        if entry:
            self._set_display_start_override(lane_index, block, ms)
        else:
            self._set_display_end_override(lane_index, block, ms)
        self.update()

    def _volume_time_offset_ms(self, lane_index: int) -> int:
        track = self._track_refs[lane_index]
        track_style = style_for_track(self._style, track)
        return (
            int(track_style.volume_time_offset_ms)
            if track_style.volume_enabled
            else int(track_style.lit_time_offset_ms)
        )

    def _effective_volume_duration_ms(self, lane_index: int, block: LineBlock) -> int:
        track = self._track_refs[lane_index]
        line = track.lines[block.line_index]
        override = getattr(line, "volume_duration_override_ms", None)
        if override is not None:
            return max(int(override), 0)
        track_style = style_for_track(self._style, track)
        if track_style.volume_enabled:
            return max(
                int(track_style.volume_duration_ms)
                - max(int(track_style.volume_waiting_time_ms), 0),
                0,
            )
        return max(
            int(track_style.signals_duration_ms)
            - max(int(track_style.lit_waiting_time_ms), 0),
            0,
        )

    def _line_volume_duration_override(
        self, lane_index: int, line_index: int
    ) -> Optional[int]:
        line = self._track_refs[lane_index].lines[line_index]
        value = getattr(line, "volume_duration_override_ms", None)
        return None if value is None else max(int(value), 0)

    def _apply_volume_edge_drag(
        self, lane_index: int, block: LineBlock, x: float
    ) -> None:
        """拖音量柱左边缘：修改本行音量柱持续时间覆盖，保留倒数前的前置等待时间。"""
        volume = block.volume_cell
        if volume is None:
            return
        sing_start = volume.end_ms
        ms = min(self._ms_for_x(x), sing_start)
        if ms >= sing_start:
            new_duration = 0
        else:
            offset = self._volume_time_offset_ms(lane_index)
            new_duration = max(
                0, min((sing_start - ms) + offset, _VOLUME_DURATION_MAX_MS)
            )
        self._set_volume_duration_override(lane_index, block, new_duration)
        self.update()

    def _set_volume_duration_override(
        self, lane_index: int, block: LineBlock, duration_ms: Optional[int]
    ) -> None:
        track = self._track_refs[lane_index]
        line = track.lines[block.line_index]
        clamped = (
            None
            if duration_ms is None
            else max(0, min(int(duration_ms), _VOLUME_DURATION_MAX_MS))
        )
        old_block = self._lanes[lane_index].block_for_line(block.line_index) or block
        old_countdown = (
            old_block.volume_cell.start_ms
            if old_block.volume_cell is not None
            else old_block.start_ms
        )
        line.volume_duration_override_ms = clamped
        track_style = style_for_track(self._style, track)
        new_prefix = _resolve_volume_prefix_ms(
            track_style, duration_override_ms=clamped
        )
        sing_start = timing_line_start_ms(line) + self._timing_display_offset_ms
        new_countdown = max(0, sing_start - new_prefix) if new_prefix > 0 else sing_start
        if (
            line.display_start_override_ms is None
            and lane_index < len(self._windows)
            and block.line_index in self._windows[lane_index]
        ):
            old_show, hide = self._windows[lane_index][block.line_index]
            if old_show < old_countdown:
                lead = old_countdown - old_show
                new_show = max(0, new_countdown - lead)
            else:
                new_show = max(0, min(old_show, new_countdown))
            self._windows[lane_index][block.line_index] = (new_show, hide)
        self._rebuild_lanes()

    def _update_block_visible_start(
        self, lane_index: int, line_index: int, visible_start_ms: int | None
    ) -> None:
        if not 0 <= lane_index < len(self._lanes):
            return
        lane = self._lanes[lane_index]
        updated = tuple(
            replace(item, visible_start_ms=visible_start_ms)
            if item.line_index == line_index and item.volume_cell is not None
            else item
            for item in lane.blocks
        )
        lanes = list(self._lanes)
        lanes[lane_index] = replace(lane, blocks=updated)
        self._lanes = tuple(lanes)
        self._lanes_pixmap = None

    def _set_display_start_override(
        self, lane_index: int, block: LineBlock, ms: int
    ) -> None:
        track = self._track_refs[lane_index]
        # ms 是 display 坐标；轨道数据存源坐标。
        track.lines[block.line_index].display_start_override_ms = max(
            ms - self._timing_display_offset_ms, 0
        )
        if lane_index < len(self._windows):
            _old_show, hide = self._windows[lane_index].get(
                block.line_index, (block.start_ms, block.end_ms)
            )
            self._windows[lane_index][block.line_index] = (ms, hide)
        if block.volume_cell is not None:
            self._update_block_visible_start(lane_index, block.line_index, ms)

    def _set_display_end_override(
        self, lane_index: int, block: LineBlock, ms: int
    ) -> None:
        track = self._track_refs[lane_index]
        # ms 是 display 坐标；轨道数据存源坐标。
        track.lines[block.line_index].display_end_override_ms = max(
            ms - self._timing_display_offset_ms, 0
        )
        if lane_index < len(self._windows):
            show, _old_hide = self._windows[lane_index].get(
                block.line_index, (block.start_ms, block.end_ms)
            )
            self._windows[lane_index][block.line_index] = (show, ms)

    def _apply_margin_value(
        self, lane_index: int, block: LineBlock, *, entry: bool, value_ms: int
    ) -> None:
        margin = max(int(value_ms), 0)
        if entry:
            self._set_display_start_override(
                lane_index,
                block,
                max(block.start_ms - margin, 0),
            )
        else:
            self._set_display_end_override(
                lane_index,
                block,
                block.end_ms + margin,
            )
        self.update()

    def _show_margin_editor(
        self,
        lane_index: int,
        block: LineBlock,
        *,
        entry: bool,
        handle_rect: QRectF,
        mode: Optional[str] = None,
    ) -> None:
        editor_mode = mode if mode is not None else ("entry" if entry else "exit")
        show_ms, hide_ms = self._selected_window(lane_index, block)
        if editor_mode == "volume":
            value = self._effective_volume_duration_ms(lane_index, block)
            old_values: object = self._line_volume_duration_override(
                lane_index, block.line_index
            )
        elif editor_mode == "entry":
            value = max(block.start_ms - show_ms, 0)
            old_values = self._line_override_values(lane_index, block.line_index)
        else:
            value = max(hide_ms - block.end_ms, 0)
            old_values = self._line_override_values(lane_index, block.line_index)

        if self._margin_editor is None:
            frame = CardWidget(self)
            frame.setObjectName("TimelineMarginEditor")
            frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            # 两行布局：上行输入 + 确定，下行「恢复自动」，避免单行过扁
            layout = QVBoxLayout(frame)
            layout.setContentsMargins(8, 6, 8, 6)
            layout.setSpacing(6)
            input_row = QHBoxLayout()
            input_row.setSpacing(6)
            label = BodyLabel("ms", frame)
            label.setObjectName("TimelineMarginEditorLabel")
            edit = LineEdit(frame)
            edit.setValidator(
                QRegularExpressionValidator(
                    QRegularExpression(_MARGIN_INPUT_PATTERN), edit
                )
            )
            edit.setClearButtonEnabled(False)
            edit.setPlaceholderText("1:30.5")
            edit.setFixedWidth(96)
            ok = caption(PrimaryPushButton("确定", frame))
            ok.setDefault(True)
            ok.setAutoDefault(True)
            input_row.addWidget(edit, 1)
            input_row.addWidget(label)
            input_row.addWidget(ok)
            action_row = QHBoxLayout()
            action_row.setSpacing(6)
            reset = caption(PushButton("恢复自动", frame))
            bind(reset.setToolTip, "清除本侧的手动覆盖，恢复按全局提前入场 / 延迟退场自动计算")
            action_row.addWidget(reset)
            action_row.addStretch(1)
            layout.addLayout(input_row)
            layout.addLayout(action_row)
            edit.returnPressed.connect(self._commit_margin_editor)
            ok.clicked.connect(self._commit_margin_editor)
            reset.clicked.connect(self._restore_margin_auto)
            self._margin_editor = frame
            self._margin_edit = edit
            self._margin_label = label
            self._margin_reset_btn = reset

        assert self._margin_editor is not None
        assert self._margin_edit is not None
        if self._margin_label is not None:
            if editor_mode == "volume":
                bind(
                    self._margin_label.setToolTip,
                    "输入格式自动识别：整数按本行音量柱持续毫秒数（2500 = 开唱前倒数 2500ms）；时间写法按期望的倒数起点时刻（1.5 或 0:01.5 = 00:01.500），不早于 0 且不晚于开唱；前置等待时间自动保留。",
                )
            else:
                bind(
                    self._margin_label.setToolTip,
                    "输入格式自动识别：整数按余量毫秒（200 = 提前 200ms 上屏）；时间写法按期望的绝对时刻（1.5 或 0:01.5 = 00:01.500 上屏 / 消失，1:30.5 = 01:30.500），自动换算所需余量。",
                )
        self._margin_editor_context = (lane_index, block, editor_mode, old_values)
        if self._margin_reset_btn is not None:
            # 该侧已是自动时没有可恢复的覆盖，禁用按钮作提示
            if editor_mode == "volume":
                bind(
                    self._margin_reset_btn.setToolTip,
                    "清除本行的音量柱时长覆盖，恢复跟随全局音量柱持续时间",
                )
                self._margin_reset_btn.setEnabled(old_values is not None)
            else:
                bind(
                    self._margin_reset_btn.setToolTip,
                    "清除本侧的手动覆盖，恢复按全局提前入场 / 延迟退场自动计算",
                )
                self._margin_reset_btn.setEnabled(
                    old_values[0 if editor_mode == "entry" else 1] is not None
                )
        self._margin_edit.blockSignals(True)
        self._margin_edit.setText(str(int(value)))
        self._margin_edit.blockSignals(False)

        lane_rect = self._lane_geometry()[lane_index][1]
        width = 224
        height = 84
        x = int(handle_rect.center().x() - width / 2)
        x = max(self._plot_left(), min(x, self.width() - width - 6))
        # 弹窗比轨道高，垂直方向以轨道中心对齐并夹在视图内
        y = int(lane_rect.center().y() - height / 2)
        y = max(int(self._ruler_rect().bottom()) + 2, min(y, self.height() - height - 2))
        self._margin_editor.setGeometry(QRect(x, y, width, height))
        self._margin_editor.raise_()
        self._margin_editor.show()
        self._margin_edit.setFocus(Qt.FocusReason.PopupFocusReason)
        self._margin_edit.selectAll()

    def _commit_margin_editor(self) -> None:
        if (
            self._margin_editor_context is None
            or self._margin_edit is None
            or self._margin_editor is None
        ):
            return
        lane_index, block, editor_mode, old_values = self._margin_editor_context
        text = self._margin_edit.text().strip()
        value_ms = _parse_margin_text_ms(text)
        if editor_mode == "volume":
            volume = block.volume_cell
            if volume is None:
                self._hide_margin_editor()
                return
            sing_start = volume.end_ms
            if ":" in text or "." in text:
                target_start_ms = min(value_ms, sing_start)
                if target_start_ms >= sing_start:
                    new_duration = 0
                else:
                    offset = self._volume_time_offset_ms(lane_index)
                    new_duration = max(
                        0,
                        min((sing_start - target_start_ms) + offset, _VOLUME_DURATION_MAX_MS),
                    )
            else:
                new_duration = max(0, min(value_ms, _VOLUME_DURATION_MAX_MS))
            self._set_volume_duration_override(lane_index, block, new_duration)
            self.update()
            self._hide_margin_editor()
            if new_duration != old_values:
                self.volumeDurationEdited.emit(
                    lane_index, block.line_index, old_values, new_duration
                )
            return
        if ":" in text or "." in text:
            # 时间写法 = 期望的绝对上屏/消失时刻，按演唱区间自动反算余量；
            # 入场不晚于开始走字、退场不早于走字结束（与拖把手同一钳制）。
            if editor_mode == "entry":
                latest = block.volume_cell.end_ms if block.volume_cell else block.start_ms
                self._set_display_start_override(lane_index, block, min(value_ms, latest))
            else:
                self._set_display_end_override(lane_index, block, max(value_ms, block.end_ms))
            self.update()
        else:
            self._apply_margin_value(
                lane_index, block, entry=(editor_mode == "entry"), value_ms=value_ms
            )
        new_values = self._line_override_values(lane_index, block.line_index)
        self._hide_margin_editor()
        if new_values != old_values:
            self.displayWindowEdited.emit(
                lane_index, block.line_index, old_values, new_values
            )

    def _restore_margin_auto(self) -> None:
        """「恢复自动」：清掉本侧的手动覆盖时刻，交回全局自动计算。

        本地 ``_windows`` 缓存先把该侧退回演唱区间（与无缓存兜底一致），
        宿主收到 :pyattr:`displayWindowEdited` 后会重算并推送真实自动值。"""
        if self._margin_editor_context is None:
            return
        lane_index, block, editor_mode, old_values = self._margin_editor_context
        track = self._track_refs[lane_index]
        if not 0 <= block.line_index < len(track.lines):
            return
        if editor_mode == "volume":
            self._set_volume_duration_override(lane_index, block, None)
            self._hide_margin_editor()
            self.update()
            if old_values is not None:
                self.volumeDurationEdited.emit(
                    lane_index, block.line_index, old_values, None
                )
            return
        is_entry_side = editor_mode == "entry"
        line = track.lines[block.line_index]
        if is_entry_side:
            line.display_start_override_ms = None
        else:
            line.display_end_override_ms = None
        if lane_index < len(self._windows):
            show, hide = self._windows[lane_index].get(
                block.line_index, (block.start_ms, block.end_ms)
            )
            self._windows[lane_index][block.line_index] = (
                (block.start_ms, hide) if is_entry_side else (show, block.end_ms)
            )
        if is_entry_side and block.volume_cell is not None:
            self._update_block_visible_start(
                lane_index, block.line_index, block.volume_cell.start_ms
            )
        new_values = self._line_override_values(lane_index, block.line_index)
        self._hide_margin_editor()
        self.update()
        if new_values != old_values:
            self.displayWindowEdited.emit(
                lane_index, block.line_index, old_values, new_values
            )

    def _hide_margin_editor(self) -> None:
        if self._margin_editor is not None:
            self._margin_editor.hide()
        self._margin_editor_context = None

    # ------------------------------------------------------------- painting

    def _theme_key(self) -> tuple:
        p = palette()
        return (p.is_dark, p.accent_primary, p.panel_bg, p.text_secondary, p.card_border)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self._lanes_pixmap = None
            self.update()
        super().changeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 — Qt override
        painter = QPainter(self)
        # 覆写 paintEvent 后 QSS 背景不再自动绘制，手动画 PE_Widget 原语补回
        option = QStyleOption()
        option.initFrom(self)
        self.style().drawPrimitive(
            QStyle.PrimitiveElement.PE_Widget, option, painter, self
        )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self._lanes:
            self._paint_empty_hint(painter)
            painter.end()
            return
        key = (
            self.width(),
            self.height(),
            self.devicePixelRatioF(),
            self.font(),
            self._timeline_duration_ms(),
            self._lanes,
            round(self._view_start_ms),
            round(self._view_span_ms),
            self._theme_key(),
        )
        if self._lanes_pixmap is None or self._pixmap_key != key:
            self._lanes_pixmap = self._render_static_pixmap()
            self._pixmap_key = key
        painter.drawPixmap(0, 0, self._lanes_pixmap)
        self._paint_selection(painter)
        self._paint_playhead(painter)
        self._paint_drag_badge(painter)
        painter.end()

    def _paint_empty_hint(self, painter: QPainter) -> None:
        p = palette()
        painter.setPen(QColor(p.text_hint))
        painter.setFont(self._timeline_label_font(9.5))
        painter.drawText(
            self.rect(),
            Qt.AlignmentFlag.AlignCenter,
            t("字幕轨道\n加载字幕后按 T1 / T2 / T3 轨道显示字符级时间色块"),
        )

    def _render_static_pixmap(self) -> QPixmap:
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._paint_ruler(painter)
        self._paint_lanes(painter)
        self._paint_zoombar(painter)
        painter.end()
        return pixmap

    def _timeline_label_font(self, size: float, *, semibold: bool = False, pixels: bool = False) -> QFont:
        font = self.font()
        # QPainter resolves inherited font attributes against its paint device.
        # An offscreen lane pixmap must use the same UI face and hinting as this widget.
        font.setFamilies(font.families())
        font.setHintingPreference(font.hintingPreference())
        if pixels:
            font.setPixelSize(int(size))
        else:
            font.setPointSizeF(size)
        if semibold:
            font.setWeight(QFont.Weight.DemiBold)
        return windows_ui_font(font, device=self)

    def _paint_ruler(self, painter: QPainter) -> None:
        p = palette()
        rect = self._ruler_rect()
        baseline = rect.bottom() - 0.5
        painter.fillRect(rect.adjusted(0, 1, 0, 0), QColor(p.input_bg))
        painter.setPen(QColor(p.input_border))
        painter.drawLine(QPointF(rect.left(), baseline), QPointF(rect.right(), baseline))

        # 主格挡位：让相邻主刻度标签间距 ≥ 72px
        px_per_ms = self._plot_width() / self._view_span_ms
        major = next(
            (step for step in _TICK_LADDER_MS if step * px_per_ms >= 72),
            _TICK_LADDER_MS[-1],
        )
        minor = max(major // 5, 200)

        font = self._timeline_label_font(8)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        tick_color = QColor(p.input_border_hover)
        label_color = QColor(p.text_secondary)
        grid = QColor(p.card_border)
        grid.setAlpha(130)
        grid_end = self._zoombar_rect().top()

        start = int(self._view_start_ms // minor) * minor
        end = int(self._view_start_ms + self._view_span_ms) + minor
        for t in range(start, end + 1, minor):
            if t < 0:
                continue
            x = self._x_for_ms(t)
            if x < rect.left() - 1 or x > rect.right() + 1:
                continue
            is_major = t % major == 0
            tick_h = 4.0 if is_major else 2.0
            painter.setPen(label_color if is_major else tick_color)
            painter.drawLine(QPointF(x, baseline - tick_h), QPointF(x, baseline))
            if is_major:
                painter.setPen(grid)
                painter.drawLine(QPointF(x, baseline + 1), QPointF(x, grid_end))
                label = _format_ms(t)
                w = metrics.horizontalAdvance(label)
                painter.setPen(label_color)
                painter.drawText(
                    QPointF(
                        min(max(x - w / 2, rect.left()), rect.right() - w),
                        baseline - tick_h - 2,
                    ),
                    label,
                )

    def _paint_lanes(self, painter: QPainter) -> None:
        p = palette()
        dark = bool(getattr(p, "is_dark", False))
        label_font = self._timeline_label_font(8.5, semibold=True)
        metrics = QFontMetrics(label_font)
        for index, (lane, rect) in enumerate(self._lane_geometry()):
            # Split the track number and name only where both lines fit.
            painter.setFont(label_font)
            label_rect = QRectF(_PAD_X, rect.top(), _LABEL_GUTTER_W - _PAD_X - 6, rect.height())
            number = f"T{index + 1}"
            if rect.height() >= metrics.height() + 21:
                badge = QRectF(label_rect.left(), rect.center().y() - 18, 30, 17)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(p.accent_subtle_bg))
                painter.drawRoundedRect(badge, 5, 5)
                painter.setPen(QColor(p.result_accent_text))
                painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, number)
                label_rect.setTop(badge.bottom() + 1)
                label = lane.name
            else:
                label = f"{number} {lane.name}"
            painter.setPen(QColor(p.text_secondary))
            painter.drawText(
                label_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                metrics.elidedText(label, Qt.TextElideMode.ElideRight, int(label_rect.width())),
            )
            painter.setPen(QColor(p.input_border))
            painter.setBrush(QColor(p.input_bg))
            painter.drawRoundedRect(rect, 5.0, 5.0)
            painter.save()
            painter.setClipRect(rect.adjusted(0, -_ROW_BADGE_H, 0, 0))
            self._paint_lane_blocks(painter, lane, rect, dark)
            painter.restore()

    def _paint_lane_blocks(
        self, painter: QPainter, lane: Lane, rect: QRectF, dark: bool
    ) -> None:
        view_start = self._view_start_ms
        view_end = view_start + self._view_span_ms

        # 第一遍：先画全部音量柱块的实际可见段，避免遮住其他句子的歌词正文。
        for block in lane.blocks:
            volume = block.volume_cell
            if volume is None:
                continue
            vis_start = (
                max(volume.start_ms, block.visible_start_ms)
                if block.visible_start_ms is not None
                else volume.start_ms
            )
            vis_end = volume.end_ms
            if vis_start >= vis_end:
                continue
            if vis_end < view_start or vis_start > view_end:
                continue
            self._paint_volume_bar(painter, block, vis_start, vis_end, rect, dark)

        # 第二遍：再画全部句块正文（字符始终在音量柱上方）。
        for block in lane.blocks:
            body_start = _block_body_start_ms(block)
            if block.end_ms < view_start or body_start > view_end:
                continue
            self._paint_lane_block(painter, block, rect, dark)

    def _paint_volume_bar(
        self,
        painter: QPainter,
        block: LineBlock,
        vis_start: int,
        vis_end: int,
        rect: QRectF,
        dark: bool,
    ) -> None:
        top = rect.top() + 2
        height = rect.height() - 4
        char_font = self._timeline_label_font(max(6.5, min(10.5, height * 0.42)))
        char_metrics = QFontMetrics(char_font)
        text_color = QColor(palette().text_primary)

        hue = self._block_hue(block)
        border = QColor.fromHsvF(hue, 0.50, 0.72)
        fill = QColor.fromHsvF(hue, 0.52, 0.42) if dark else QColor.fromHsvF(hue, 0.30, 0.95)

        left = self._x_for_ms(vis_start)
        right = self._x_for_ms(vis_end)
        if right <= left:
            return
        area = QRectF(left, top, right - left, height)
        painter.setPen(border)
        painter.setBrush(fill)
        painter.drawRoundedRect(area, 2.0, 2.0)

        painter.setFont(char_font)
        painter.setPen(text_color)
        label = property_text("音量柱")
        if area.width() >= char_metrics.horizontalAdvance(label) + 4:
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, label)
        elif area.width() >= 9:
            for i in range(3):
                x = area.center().x() - 3 + 3 * i
                painter.drawLine(
                    QPointF(x, area.center().y() + 4),
                    QPointF(x, area.center().y() + 1 - 2 * i),
                )

    def _paint_lane_block(
        self,
        painter: QPainter,
        block: LineBlock,
        rect: QRectF,
        dark: bool,
    ) -> None:
        top = rect.top() + 2
        height = rect.height() - 4
        char_font = self._timeline_label_font(max(6.5, min(10.5, height * 0.42)))
        char_metrics = QFontMetrics(char_font)
        text_color = QColor(palette().text_primary)
        # Keep singer/row hues independent of the lightness of the workspace.
        hue = self._block_hue(block)
        fill = QColor.fromHsvF(hue, 0.43, 0.33) if dark else QColor.fromHsvF(hue, 0.14, 0.99)
        border = QColor.fromHsvF(hue, 0.44, 0.70 if dark else 0.80)
        separator = QColor.fromHsvF(hue, 0.32, 0.49 if dark else 0.87)

        x0 = self._x_for_ms(_block_body_start_ms(block))
        x1 = max(self._x_for_ms(block.end_ms), x0 + 2)
        block_rect = QRectF(x0, top, x1 - x0, height)
        painter.setPen(border)
        painter.setBrush(fill)
        painter.drawRoundedRect(block_rect, 2.0, 2.0)

        if block.wipe_warning is not None:
            self._paint_wipe_warning(painter, block, block_rect, rect)

        if block.wipe_reverse:
            _paint_wipe_reverse_marker(painter, block_rect, border)
        if block.volume_head is not None or block.lit_head is not None:
            _paint_host_override_markers(painter, block_rect, border, block)

        painter.setFont(char_font)
        compact_font = compact_metrics = None
        for cell in block.cells:
            cx0 = self._x_for_ms(cell.start_ms)
            cx1 = self._x_for_ms(cell.end_ms)
            if cx1 < rect.left() or cx0 > rect.right():
                continue
            cell_w = cx1 - cx0
            if cx0 > x0 + 1:
                painter.setPen(separator)
                painter.drawLine(
                    QPointF(cx0, top + 1), QPointF(cx0, top + height - 1)
                )
            # At narrow widths a short syllable may still fit a 12px glyph.
            # Measure the smaller face lazily, only when building the static layer.
            compact = cell_w < char_metrics.horizontalAdvance(cell.text) + 2
            if compact:
                if cell_w < 12 or char_font.pointSizeF() <= 9:
                    continue
                if compact_metrics is None:
                    compact_font = self._timeline_label_font(9)
                    compact_metrics = QFontMetrics(compact_font)
                if cell_w < compact_metrics.horizontalAdvance(cell.text) + 2:
                    continue
                painter.setFont(compact_font)
            painter.setPen(text_color)
            painter.drawText(
                QRectF(cx0, top, cell_w, height),
                Qt.AlignmentFlag.AlignCenter,
                cell.text,
            )
            if compact:
                painter.setFont(char_font)

        badge = self._row_badge_rect(block, rect)
        if badge is not None:
            # A small tab sits above the block, leaving the lyric cells intact.
            painter.save()
            badge_font = self._row_badge_font()
            painter.setFont(badge_font)
            warning = block.wipe_warning is not None
            painter.setPen(QColor("#B7791F") if warning else border)
            painter.setBrush(QColor("#FFF3D6") if warning else QColor(palette().panel_bg))
            painter.drawRoundedRect(badge, 2.0, 2.0)
            label = QFontMetrics(badge_font).elidedText(
                self._row_badge_text(block), Qt.TextElideMode.ElideRight,
                max(int(badge.width()) - 4, 0),
            )
            painter.setPen(QColor("#855000") if warning else QColor(palette().text_primary))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)
            painter.restore()

    def _paint_wipe_warning(
        self, painter: QPainter, block: LineBlock, block_rect: QRectF, lane_rect: QRectF,
    ) -> None:
        warning = block.wipe_warning
        left = max(self._x_for_ms(warning.start_ms), block_rect.left(), lane_rect.left())
        right = min(self._x_for_ms(warning.end_ms), block_rect.right(), lane_rect.right())
        if right <= left:
            return
        area = QRectF(left, block_rect.top(), right - left, block_rect.height())
        painter.save()
        painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
        painter.fillRect(area, QColor(255, 190, 60, 72))
        painter.setPen(QPen(QColor(180, 110, 15, 100), 1.0))
        height = area.height()
        for x in range(math.floor(left - height), math.ceil(right), 8):
            painter.drawLine(QPointF(x, area.bottom()), QPointF(x + height, area.top()))
        painter.restore()
        painter.save()
        painter.setPen(QPen(QColor("#B7791F"), 1.5, Qt.PenStyle.DashLine))
        boundary = self._x_for_ms(warning.start_ms)
        if lane_rect.left() <= boundary <= lane_rect.right():
            painter.drawLine(QPointF(boundary, area.top()), QPointF(boundary, area.bottom()))
        painter.restore()

    @staticmethod
    def _row_badge_text(block: LineBlock) -> str:
        label = block.display_row.label if block.display_row is not None else ""
        if block.wipe_warning is not None:
            return t("! {label} 走字受挤压", label=label).strip()
        return label

    def _row_badge_font(self) -> QFont:
        return self._timeline_label_font(10, semibold=True, pixels=True)

    def _row_badge_rect(self, block: LineBlock, rect: QRectF) -> QRectF | None:
        if block.display_row is None and block.wipe_warning is None:
            return None
        x0 = max(self._x_for_ms(_block_body_start_ms(block)), rect.left())
        x1 = min(self._x_for_ms(block.end_ms), rect.right())
        if x1 <= x0:
            return None
        width = QFontMetrics(self._row_badge_font()).horizontalAdvance(self._row_badge_text(block)) + 8
        return QRectF(x0, rect.top() + 3 - _ROW_BADGE_H,
                      min(float(width), x1 - x0), float(_ROW_BADGE_H))

    def _paint_zoombar(self, painter: QPainter) -> None:
        p = palette()
        rect = self._zoombar_rect()
        cy = rect.center().y()
        track = QRectF(rect.left(), cy - 3, rect.width(), 6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(p.progress_bg))
        painter.drawRoundedRect(track, 3.0, 3.0)

        x0, x1 = self._zoombar_thumb_span()
        accent = QColor(p.accent_primary)
        thumb_fill = QColor(accent)
        thumb_fill.setAlpha(90)
        painter.setBrush(thumb_fill)
        painter.drawRoundedRect(QRectF(x0, cy - 3, max(x1 - x0, 2), 6), 3.0, 3.0)
        # 两端圆形把手（对标 Sayatoo 缩放条）
        painter.setPen(accent)
        painter.setBrush(QColor(p.panel_bg))
        for x in (x0, x1):
            painter.drawEllipse(QPointF(x, cy), 5.0, 5.0)

    def _paint_selection(self, painter: QPainter) -> None:
        """逐轨高亮选中句，并在各自的轨道下方绘制虚线余量框。"""
        accent = QColor(palette().accent_primary)
        fill = QColor(accent)
        fill.setAlpha(28)
        for lane_index in self._selected_lines:
            handles = self._handle_rects(lane_index)
            if handles is None:
                continue
            left_rect, right_rect, _, block = handles

            lane_rect = self._lane_rect(lane_index)
            body_start = _block_body_start_ms(block)
            vis_span = self._volume_visible_span(lane_index, block)
            if vis_span is not None and vis_span[0] < vis_span[1]:
                highlight_start = min(vis_span[0], body_start)
            else:
                highlight_start = body_start
            x0 = self._x_for_ms(highlight_start)
            x1 = max(self._x_for_ms(block.end_ms), x0 + 2)
            painter.save()
            painter.setClipRect(lane_rect.adjusted(-1, -_ROW_BADGE_H, 1, 2))
            painter.setPen(QPen(accent, 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(
                QRectF(x0, lane_rect.top() + 1, x1 - x0, lane_rect.height() - 2),
                2.0,
                2.0,
            )
            painter.setClipRect(self._handle_strip_rect(lane_index))
            painter.setPen(QPen(accent, 1.0, Qt.PenStyle.DashLine))
            painter.setBrush(fill)
            for rect in (left_rect, right_rect):
                if rect is not None:
                    painter.drawRect(rect)
            painter.restore()

    def _paint_playhead(self, painter: QPainter) -> None:
        ms = min(self._time_ms, self._timeline_duration_ms())
        x = self._x_for_ms(ms)
        rect = self._ruler_rect()
        if x < rect.left() or x > rect.right():
            return
        # Keep ruler labels readable. Only the playhead moves on playback.
        accent = QColor(palette().accent_primary)
        y = rect.bottom()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawPolygon(QPolygonF([
            QPointF(x - 5, y - 4), QPointF(x + 5, y - 4), QPointF(x, y + 3),
        ]))
        painter.setPen(QPen(accent, 1.5))
        painter.drawLine(QPointF(x, y), QPointF(x, self._zoombar_rect().top()))

    def _drag_badge_content(self) -> Optional[tuple[str, str, int]]:
        """Return the SUG-style delta and absolute time for a margin drag."""

        if self._drag is None or self._drag[0] not in ("lead", "tail", "volume_edge"):
            return None
        mode, lane_index, block, _old_values, anchor_ms = self._drag
        if mode == "volume_edge":
            live_block = self._lanes[lane_index].block_for_line(block.line_index) or block
            span = self._volume_visible_span(lane_index, live_block)
            current_ms = span[0] if span is not None else anchor_ms
        else:
            show_ms, hide_ms = self._selected_window(lane_index, block)
            current_ms = show_ms if mode == "lead" else hide_ms
        delta = int(current_ms) - int(anchor_ms)
        sign = "+" if delta >= 0 else "−"
        return (
            f"Δ {sign}{abs(delta)} ms",
            f"→ {_format_precise_ms(current_ms)}",
            int(current_ms),
        )

    def _paint_drag_badge(self, painter: QPainter) -> None:
        """Paint the live margin adjustment beside its current time boundary."""

        content = self._drag_badge_content()
        if content is None:
            return
        line1, line2, current_ms = content
        strip = self._handle_strip_rect(self._drag[1])
        if self._snap_guide is not None:
            other, target = self._snap_guide
            guide_x = self._x_for_ms(target)
            source = QPointF(guide_x, strip.center().y())
            destination = QPointF(guide_x, self._handle_strip_rect(other).center().y())
            painter.save()
            accent = QColor(palette().accent_primary)
            painter.setPen(QPen(accent, 1.5, Qt.PenStyle.DashLine))
            painter.drawLine(source, destination)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            for point in (source, destination):
                painter.drawEllipse(point, 3.0, 3.0)
            painter.restore()
        font = self._timeline_label_font(8.0)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        pad = 5
        line_h = metrics.height()
        box_w = max(
            metrics.horizontalAdvance(line1),
            metrics.horizontalAdvance(line2),
        ) + pad * 2
        box_h = line_h * 2 + pad * 2
        x = self._x_for_ms(current_ms) + 8
        y = strip.top() - box_h - 6
        x = max(2.0, min(x, float(self.width() - box_w - 2)))
        y = max(float(_RULER_H + 2), y)
        badge = QRectF(x, y, float(box_w), float(box_h))

        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 180))
        painter.drawRoundedRect(badge, 4.0, 4.0)
        painter.setPen(QColor(palette().accent_primary))
        baseline = y + pad + metrics.ascent()
        painter.drawText(QPointF(x + pad, baseline), line1)
        painter.drawText(QPointF(x + pad, baseline + line_h), line2)
        painter.restore()

    # ------------------------------------------------------------------ mouse

    def mousePressEvent(self, event) -> None:  # noqa: N802 — Qt override
        if event.button() != Qt.MouseButton.LeftButton or not self._lanes:
            super().mousePressEvent(event)
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        pos = event.position()
        if (
            self._margin_editor is not None
            and self._margin_editor.isVisible()
            and not self._margin_editor.geometry().contains(pos.toPoint())
        ):
            self._hide_margin_editor()
        if pos.x() < self._plot_left():
            super().mousePressEvent(event)
            return
        if self._zoombar_rect().contains(pos):
            self._press_zoombar(pos)
            event.accept()
            return
        hit = self._hit_handle(pos)
        if hit is not None:
            lane_index, block, entry, _rect = hit
            if self._selected != (lane_index, block.line_index):
                self._select_block(lane_index, block)
                self.lineSelected.emit(lane_index, block.line_index)
            # 按下时记住旧覆盖值，松手时作为一次可撤销的编辑上报
            old_values = self._line_override_values(lane_index, block.line_index)
            show_ms, hide_ms = self._selected_window(lane_index, block)
            mode, anchor = ("lead", show_ms) if entry else ("tail", hide_ms)
            self._drag = (mode, lane_index, block, old_values, anchor)
            hide_fluent_tooltip(parent=self)
            event.accept()
            return
        if self._ruler_rect().contains(pos):
            self._drag = ("scrub",)
            self.seekRequested.emit(self._ms_for_x(pos.x()))
            event.accept()
            return
        volume_edge = self._hit_volume_edge(pos)
        if volume_edge is not None:
            lane_index, block = volume_edge
            self._select_block(lane_index, block)
            self.lineSelected.emit(lane_index, block.line_index)
            old_duration = self._line_volume_duration_override(
                lane_index, block.line_index
            )
            span = self._volume_visible_span(lane_index, block)
            anchor_ms = span[0] if span is not None else block.start_ms
            self._drag = ("volume_edge", lane_index, block, old_duration, anchor_ms)
            hide_fluent_tooltip(parent=self)
            self.update()
            event.accept()
            return
        lane_index, block, cell = self._hit_test(pos.x(), pos.y())
        if block is not None:
            # 单击句子 → 选中（出现显示/隐藏余量把手）并跳到点击的字符
            self._select_block(lane_index, block)
            self.lineSelected.emit(lane_index, block.line_index)
            if cell is not None and cell is block.volume_cell:
                span = self._volume_visible_span(lane_index, block)
                seek_ms = span[0] if span is not None else cell.start_ms
            else:
                seek_ms = cell.start_ms if cell is not None else block.start_ms
            self.seekRequested.emit(seek_ms)
        else:
            if lane_index is None:
                self._selected_lines.clear()
            else:
                self._selected_lines.pop(lane_index, None)
            self.seekRequested.emit(self._ms_for_x(pos.x()))
        self.update()
        event.accept()

    def contextMenuEvent(self, event) -> None:  # noqa: N802 — Qt override
        """右键句子块：弹出「反向走字」勾选菜单，手动设置/取消反向标记。"""
        if self._lanes:
            pos = event.pos()
            lane_index, block, _cell = self._hit_test(float(pos.x()), float(pos.y()))
            if (
                block is not None
                and lane_index is not None
                and 0 <= lane_index < len(self._track_refs)
            ):
                self._show_wipe_reverse_menu(lane_index, block, event.globalPos())
                event.accept()
                return
        menu = RoundMenu(parent=self)
        self._add_color_menu(menu)
        menu.exec(event.globalPos())
        event.accept()

    def _add_color_menu(self, menu: RoundMenu) -> None:
        submenu = RoundMenu(t("着色方式"), menu)
        for mode, label in (("row", t("按显示行")), ("singer", t("按演唱者"))):
            action = Action(label, submenu)
            action.setCheckable(True)
            action.setChecked(self._color_mode == mode)
            action.triggered.connect(
                lambda _checked=False, mode=mode: self.set_color_mode(mode)
            )
            submenu.addAction(action)
        menu.addMenu(submenu)

    def _show_wipe_reverse_menu(
        self, lane_index: int, block: LineBlock, global_pos: QPoint
    ) -> None:
        line = self._track_refs[lane_index].lines[block.line_index]
        menu = RoundMenu(parent=self)
        action = Action(t("反向走字"), menu)
        action.setCheckable(True)
        action.setChecked(bool(line.wipe_reverse))
        action.setToolTip(t("反向消费本行时间戳（横排从右往左、竖排从下往上走字）"))
        action.triggered.connect(
            lambda _checked=False, li=lane_index, ri=block.line_index: (
                self._toggle_wipe_reverse(li, ri)
            )
        )
        menu.addAction(action)
        menu.addSeparator()
        # 挂载行开关（三态子菜单）：与歌词列表右键同一套选项。
        for fx_title, fx_field, fx_signal in (
            (t("音量柱特效"), "volume_head_override", self.volumeHostEdited),
            (t("指示灯特效"), "lit_head_override", self.litHostEdited),
        ):
            fx_menu = RoundMenu(fx_title, menu)
            current = getattr(line, fx_field, None)
            for fx_label, fx_value, fx_tip in (
                (t("跟随默认（段首）"), None, t("默认模式：只挂每段第一行")),
                (t("强制开启"), True, t("本行强制挂载（非段首行也生效）")),
                (t("强制关闭"), False, t("本行强制不挂（段首行也不挂）")),
            ):
                fx_action = Action(fx_label, fx_menu)
                fx_action.setCheckable(True)
                fx_action.setChecked(current is fx_value)
                fx_action.setToolTip(fx_tip)
                fx_action.triggered.connect(
                    lambda _checked=False, li=lane_index, ri=block.line_index,
                    fname=fx_field, sig=fx_signal, v=fx_value: (
                        self._set_head_override(li, ri, fname, sig, v)
                    )
                )
                fx_menu.addAction(fx_action)
            menu.addMenu(fx_menu)
        menu.addSeparator()
        self._add_color_menu(menu)
        menu.exec(global_pos)

    def _set_head_override(
        self,
        lane_index: int,
        line_index: int,
        field_name: str,
        signal,
        value: object,
    ) -> None:
        """写入挂载行覆盖：重建块快照并上报宿主（undo/刷新由宿主统一处理）。"""
        track = self._track_refs[lane_index]
        if not 0 <= line_index < len(track.lines):
            return
        line = track.lines[line_index]
        old_value = getattr(line, field_name, None)
        if old_value is value:
            return
        setattr(line, field_name, value)
        self._rebuild_lanes()
        self.update()
        signal.emit(lane_index, line_index, old_value, value)

    def _toggle_wipe_reverse(self, lane_index: int, line_index: int) -> None:
        """翻转某句反向走字：写有效标记 + 手动覆盖，重建块快照并上报宿主。"""
        track = self._track_refs[lane_index]
        if not 0 <= line_index < len(track.lines):
            return
        line = track.lines[line_index]
        old_values = (line.wipe_reverse_override, bool(line.wipe_reverse))
        new_value = not bool(line.wipe_reverse)
        line.wipe_reverse = new_value
        line.wipe_reverse_override = new_value
        self._rebuild_lanes()
        self.update()
        self.wipeReverseEdited.emit(
            lane_index, line_index, old_values, (new_value, new_value)
        )

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 — Qt override
        if event.button() != Qt.MouseButton.LeftButton or not self._lanes:
            super().mouseDoubleClickEvent(event)
            return
        pos = event.position()
        hit = self._hit_handle(pos)
        if hit is not None:
            lane_index, block, entry, rect = hit
            self._drag = None
            hide_fluent_tooltip(parent=self)
            self._show_margin_editor(lane_index, block, entry=entry, handle_rect=rect)
            event.accept()
            return
        volume_hit = self._hit_volume_bar(pos)
        if volume_hit is not None:
            lane_index, block, volume_rect = volume_hit
            self._select_block(lane_index, block)
            self._drag = None
            hide_fluent_tooltip(parent=self)
            self._show_margin_editor(
                lane_index,
                block,
                entry=True,
                handle_rect=volume_rect,
                mode="volume",
            )
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _press_zoombar(self, pos) -> None:
        x0, x1 = self._zoombar_thumb_span()
        if abs(pos.x() - x0) <= 8:
            self._drag = ("zoom_left",)
        elif abs(pos.x() - x1) <= 8:
            self._drag = ("zoom_right",)
        elif x0 <= pos.x() <= x1:
            grab_ms = self._zoombar_ms_for_x(pos.x()) - self._view_start_ms
            self._drag = ("pan", grab_ms)
        else:
            # 点滑块外：视口跳到该处居中，然后转为平移拖动
            center = self._zoombar_ms_for_x(pos.x())
            self._set_view(center - self._view_span_ms / 2, self._view_span_ms)
            self._drag = ("pan", self._view_span_ms / 2)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 — Qt override
        pos = event.position()
        if self._drag is not None:
            mode = self._drag[0]
            if mode == "scrub":
                self.seekRequested.emit(self._ms_for_x(pos.x()))
            elif mode in ("lead", "tail"):
                self._apply_margin_drag(
                    self._drag[1], self._drag[2], pos.x(),
                    entry=mode == "lead",
                    snap=not (event.modifiers() & Qt.KeyboardModifier.AltModifier),
                )
            elif mode == "volume_edge":
                self._apply_volume_edge_drag(self._drag[1], self._drag[2], pos.x())
            elif mode == "pan":
                self._set_view(
                    self._zoombar_ms_for_x(pos.x()) - self._drag[1],
                    self._view_span_ms,
                )
            elif mode == "zoom_left":
                end = self._view_start_ms + self._view_span_ms
                new_start = min(
                    self._zoombar_ms_for_x(pos.x()), end - _MIN_VIEW_SPAN_MS
                )
                self._set_view(new_start, end - new_start)
            elif mode == "zoom_right":
                start = self._view_start_ms
                new_end = max(
                    self._zoombar_ms_for_x(pos.x()), start + _MIN_VIEW_SPAN_MS
                )
                self._set_view(start, new_end - start)
            event.accept()
            return
        if not self._lanes:
            super().mouseMoveEvent(event)
            return
        self._update_hover(event, pos)
        super().mouseMoveEvent(event)

    def _update_hover(self, event, pos) -> None:
        hit = self._hit_handle(pos)
        if hit is not None:
            lane_index, block, entry, _rect = hit
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            show_fluent_tooltip(
                self._animation_tooltip(lane_index, block, entry=entry),
                parent=self,
                global_pos=event.globalPosition().toPoint(),
            )
            return
        if self._zoombar_rect().contains(pos):
            x0, x1 = self._zoombar_thumb_span()
            if abs(pos.x() - x0) <= 8 or abs(pos.x() - x1) <= 8:
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            else:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            hide_fluent_tooltip(parent=self)
            return
        volume_edge = self._hit_volume_edge(pos)
        if volume_edge is not None:
            lane_index, block = volume_edge
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            span = self._volume_visible_span(lane_index, block)
            show_fluent_tooltip(
                _volume_bar_tooltip(block, span[0] if span is not None else None),
                parent=self,
                global_pos=event.globalPosition().toPoint(),
            )
            return
        lane_index, block, cell = self._hit_test(pos.x(), pos.y())
        if block is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            if (
                lane_index is not None
                and cell is not None
                and cell is block.volume_cell
            ):
                span = self._volume_visible_span(lane_index, block)
                tooltip = _volume_bar_tooltip(
                    block, span[0] if span is not None else None
                )
            else:
                tooltip = _line_block_tooltip(block)
            show_fluent_tooltip(
                tooltip,
                parent=self,
                global_pos=event.globalPosition().toPoint(),
            )
        else:
            self.unsetCursor()
            hide_fluent_tooltip(parent=self)

    def _animation_tooltip(
        self, lane_index: int, block: LineBlock, *, entry: bool
    ) -> str:
        track = self._track_refs[lane_index]
        line = track.lines[block.line_index]
        lane = self._lanes[lane_index]
        style = apply_section_edge_animation(
            style_for_track(self._style, track),
            block.line_index in lane.section_heads, block.line_index in lane.section_tails,
        )
        show_ms, hide_ms = self._selected_window(lane_index, block)
        offset = self._timing_display_offset_ms
        volume = block.volume_cell
        effective = clamp_line_animation_durations(
            style_with_line_animation(style, line), line, show_ms - offset, hide_ms - offset,
            volume_prefix_ms=volume.end_ms - volume.start_ms if volume else 0,
        )
        if entry:
            animation = effective.entry_anim
            label = property_text(effect_label("entry", animation))
            # 余量 = 把手框本身的宽度（上屏 → 开始走字），与特效时长各算各的
            margin_ms = max(block.start_ms - show_ms, 0)
            duration_ms = effective.entry_lead_ms
            phase = t("入场")
            range_start, range_end = show_ms, max(show_ms, block.start_ms)
        else:
            animation = effective.exit_anim
            label = property_text(effect_label("exit", animation))
            margin_ms = max(hide_ms - block.end_ms, 0)
            duration_ms = effective.exit_fade_ms
            phase = t("退场")
            range_start, range_end = block.end_ms, hide_ms
        head = (
            t("{phase}覆盖：{range_start} → {range_end}（{margin_ms} ms）", phase=phase, range_start=_format_precise_ms(range_start), range_end=_format_precise_ms(range_end), margin_ms=margin_ms)
        )
        if animation == "none":
            text = f"{head}：{label}"
        else:
            text = f"{head}：{label}（{duration_ms} ms）"
        if len(self._lanes) > 1:
            text += "\n" + t(
                "拖动可对齐其他轨道所选句的{phase}时间。按住 {key} 暂停吸附。",
                phase=phase,
                key="⌥" if sys.platform == "darwin" else "Alt",
            )
        return text + _wipe_warning_tooltip(block)

    def _line_override_values(
        self, lane_index: int, line_index: int
    ) -> tuple[Optional[int], Optional[int]]:
        line = self._track_refs[lane_index].lines[line_index]
        return line.display_start_override_ms, line.display_end_override_ms

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 — Qt override
        if self._drag is not None and self._drag[0] == "volume_edge":
            _mode, lane_index, block, old_duration, _anchor_ms = self._drag
            new_duration = self._line_volume_duration_override(
                lane_index, block.line_index
            )
            if new_duration != old_duration:
                self.volumeDurationEdited.emit(
                    lane_index, block.line_index, old_duration, new_duration
                )
        elif self._drag is not None and self._drag[0] in ("lead", "tail"):
            # 拖动结束才通知宿主刷新预览，避免拖动中反复重渲染
            _mode, lane_index, block, old_values, _anchor_ms = self._drag
            new_values = self._line_override_values(lane_index, block.line_index)
            if new_values != old_values:
                self.displayWindowEdited.emit(
                    lane_index, block.line_index, old_values, new_values
                )
        if self._drag is not None:
            self._snap_guide = None
            self._drag = None
            self.update()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 — Qt override
        if not self._lanes:
            super().wheelEvent(event)
            return
        if sys.platform == "darwin" and (
            not event.pixelDelta().isNull()
            or event.phase() != Qt.ScrollPhase.NoScrollPhase
            or event.pointingDevice().type() == QInputDevice.DeviceType.TouchPad
        ):
            self._trackpad_scroll(event)
            return
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta == 0:
            super().wheelEvent(event)
            return
        notches = delta / 120.0
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            anchor = self._ms_for_x(event.position().x())
            self._zoom_about(anchor, 0.8**notches)
        else:
            self._pan_by(-notches * self._view_span_ms * 0.15)
        event.accept()

    def _reset_navigation(self) -> None:
        self._scroll_axis = None
        self._scroll_active = False
        self._pinch_active = False
        self._manual_view_until = 0.0

    def _trackpad_scroll(self, event) -> None:
        phase = event.phase()
        if phase == Qt.ScrollPhase.ScrollBegin:
            self._scroll_axis = None
        delta = event.pixelDelta()
        if delta.isNull():
            delta = event.angleDelta()
            dx, dy = delta.x() / 3.0, delta.y() / 3.0
        else:
            dx, dy = float(delta.x()), float(delta.y())
        if self._scroll_axis is None or phase == Qt.ScrollPhase.NoScrollPhase:
            if dx or dy:
                self._scroll_axis = "horizontal" if abs(dx) > abs(dy) else "vertical"
        horizontal = self._scroll_axis == "horizontal"
        self._scroll_active = horizontal and phase not in (
            Qt.ScrollPhase.ScrollEnd, Qt.ScrollPhase.NoScrollPhase,
        )
        if horizontal:
            # Qt already applies the user's natural-scroll preference.
            self._manual_view_until = time.monotonic() + 6.0
            self._pan_by(-dx * self._view_span_ms / self._plot_width())
            event.accept()
        else:
            event.ignore()
        if phase in (Qt.ScrollPhase.ScrollEnd, Qt.ScrollPhase.NoScrollPhase):
            self._scroll_axis = None

    def event(self, event) -> bool:
        if (event.type() == QEvent.Type.NativeGesture
                and sys.platform == "darwin" and self._lanes):
            kind = event.gestureType()
            if kind == Qt.NativeGestureType.BeginNativeGesture:
                self._pinch_active = True
            elif kind == Qt.NativeGestureType.EndNativeGesture:
                if self._pinch_active:
                    self._manual_view_until = time.monotonic() + 6.0
                self._pinch_active = False
            elif kind == Qt.NativeGestureType.ZoomNativeGesture:
                factor = 1.0 + event.value()
                if math.isfinite(factor) and factor > 0.0:
                    self._manual_view_until = time.monotonic() + 6.0
                    x = self.mapFromGlobal(event.globalPosition()).x()
                    self._zoom_about(self._ms_for_x(x), 1.0 / factor)
            else:
                return super().event(event)
            event.accept()
            return True
        elif event.type() in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide):
            self._reset_navigation()
        return super().event(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 — Qt override
        self.unsetCursor()
        hide_fluent_tooltip(parent=self)
        super().leaveEvent(event)


def _format_ms(ms: int) -> str:
    total_seconds = max(int(ms), 0) // 1000
    return f"{total_seconds // 60:02d}:{total_seconds % 60:02d}"


def _paint_host_override_markers(
    painter: QPainter, block_rect: QRectF, color: QColor, block: "LineBlock"
) -> None:
    """挂载行开关标记：块右下角方点=音量柱、圆点=指示灯。

    实心点 = 强制开（非段首行也挂），空心点 = 强制关（段首行也不挂）；
    与左下角的反向走字箭头分居两端，互不遮挡。块太矮时只画方点。"""
    size = max(3.0, min(4.5, block_rect.height() * 0.22))
    cy = block_rect.bottom() - 2.2
    pen = QPen(color, 1.2)
    painter.setPen(pen)
    if block.volume_head is not None:
        cx = block_rect.right() - 2.6 - size / 2
        rect = QRectF(cx - size / 2, cy - size / 2, size, size)
        painter.setBrush(color if block.volume_head is True else Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
    if block.lit_head is not None:
        offset = size + 3.2 if block.volume_head is not None else 0.0
        cx = block_rect.right() - 2.6 - offset - size / 2
        painter.setBrush(color if block.lit_head is True else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), size / 2, size / 2)
    painter.setBrush(Qt.BrushStyle.NoBrush)

def _paint_wipe_reverse_marker(
    painter: QPainter, block_rect: QRectF, color: QColor
) -> None:
    """反向走字标记：块底左端一条指向左的短箭头（横排反向 = 从右往左走字）。

    画在块底部边缘，避开居中的字符文本；块太窄放不下箭头时退化为左缘
    竖条，保证任何宽度下标记都可见。"""
    if block_rect.width() >= 18.0:
        baseline = block_rect.bottom() - 2.2
        tip_x = block_rect.left() + 3.0
        tail_x = min(
            block_rect.left() + 18.0,
            block_rect.right() - 2.0,
        )
        size = max(2.2, min(3.2, block_rect.height() * 0.18))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(tip_x, baseline),
                    QPointF(tip_x + size * 1.6, baseline - size),
                    QPointF(tip_x + size * 1.6, baseline + size),
                ]
            )
        )
        pen = QPen(color, 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawLine(
            QPointF(tip_x + size * 1.6, baseline), QPointF(tail_x, baseline)
        )
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRect(
            QRectF(
                block_rect.left(),
                block_rect.top() + 2.0,
                2.5,
                block_rect.height() - 4.0,
            )
        )


def _format_precise_ms(ms: int) -> str:
    value = max(int(ms), 0)
    total_seconds, millis = divmod(value, 1000)
    return f"{total_seconds // 60:02d}:{total_seconds % 60:02d}.{millis:03d}"


def _parse_margin_text_ms(text: str) -> int:
    """把输入文本解析为毫秒值并钳制到 ``[0, 上限]``。

    - 纯整数（``200``）→ 毫秒，直接作为余量（与拖把手一致）；
    - 时间写法：不带冒号的小数（``1.5``）按秒、带冒号（``1:30.5``）按
      分:秒.毫秒，换算出的毫秒值是**期望的绝对上屏/消失时刻**，由
      :meth:`_commit_margin_editor` 按演唱区间反算成余量。

    空文本或无法解析一律按 0 处理（与空输入提交 = 清零余量的旧语义一致）。
    """
    text = str(text).strip()
    if not text:
        return 0
    try:
        if ":" in text:
            minutes_part, seconds_part = text.rsplit(":", 1)
            total_seconds = float(minutes_part or "0") * 60.0 + float(
                seconds_part or "0"
            )
            return max(0, min(int(round(total_seconds * 1000.0)), _MARGIN_MS_MAX))
        if "." in text:
            return max(0, min(int(round(float(text) * 1000.0)), _MARGIN_MS_MAX))
        return max(0, min(int(text), _MARGIN_MS_MAX))
    except (ValueError, OverflowError):
        # round(NaN)/round(inf) 与非法字符都会落到这里：按 0 处理
        return 0


def _block_body_start_ms(block: LineBlock) -> int:
    """Start of the lyric body (excluding any inline volume bar countdown)."""
    if block.volume_cell is not None:
        return (
            min(block.volume_cell.end_ms, block.cells[0].start_ms)
            if block.cells
            else block.volume_cell.end_ms
        )
    return block.start_ms


def _volume_bar_tooltip(block: LineBlock, show_ms: Optional[int] = None) -> str:
    volume = block.volume_cell
    if volume is None:
        return _line_block_tooltip(block)
    effective_show = (
        int(show_ms)
        if show_ms is not None
        else (
            int(block.visible_start_ms)
            if block.visible_start_ms is not None
            else volume.start_ms
        )
    )
    countdown_start = volume.start_ms
    countdown_end = volume.end_ms
    total_ms = max(countdown_end - countdown_start, 0)
    visible_start = max(countdown_start, min(effective_show, countdown_end))
    visible_ms = max(countdown_end - visible_start, 0)
    clipped_ms = max(visible_start - countdown_start, 0)
    if clipped_ms > 0:
        return t(
            "音量柱倒数：{countdown_start} → {countdown_end}（{total_ms} ms）\n实际显示：{visible_start} → {visible_end}（{visible_ms} ms，已截掉开头 {clipped_ms} ms）\n拖动左边缘或双击可调整显示长度。",
            countdown_start=_format_precise_ms(countdown_start),
            countdown_end=_format_precise_ms(countdown_end),
            total_ms=total_ms,
            visible_start=_format_precise_ms(visible_start),
            visible_end=_format_precise_ms(countdown_end),
            visible_ms=visible_ms,
            clipped_ms=clipped_ms,
        )
    return t(
        "音量柱倒数：{countdown_start} → {countdown_end}（{total_ms} ms）\n实际显示：{visible_start} → {visible_end}（{visible_ms} ms）\n拖动左边缘或双击可调整显示长度。",
        countdown_start=_format_precise_ms(countdown_start),
        countdown_end=_format_precise_ms(countdown_end),
        total_ms=total_ms,
        visible_start=_format_precise_ms(visible_start),
        visible_end=_format_precise_ms(countdown_end),
        visible_ms=visible_ms,
    )


def _line_block_tooltip(block: LineBlock) -> str:
    singer = f"{block.singer_label}：" if block.singer_label else ""
    reverse = t("\n反向走字（右键可取消）") if block.wipe_reverse else ""
    volume = (
        t("\n音量柱特效：强制开") if block.volume_head is True
        else t("\n音量柱特效：强制关") if block.volume_head is False
        else ""
    )
    lit = (
        t("\n指示灯特效：强制开") if block.lit_head is True
        else t("\n指示灯特效：强制关") if block.lit_head is False
        else ""
    )
    row = block.display_row
    layout_name = row.layout_name if row else ""
    if row is not None and row.layout_id == "default":
        if layout_name == f"{row.count} 行布局（默认）":
            layout_name = t("{lines} 行布局（默认）", lines=row.count)
        elif layout_name == "单行布局":
            layout_name = t(layout_name)
    position = (
        t("\n{layout_name} · 第 {row}/{count} 行", layout_name=layout_name, row=row.row + 1, count=row.count)
        if row is not None else ""
    )
    return (
        t("开始：{start_ms}\n结束：{end_ms}\n{singer}{value}{position}{reverse}{volume}{lit}{block}", start_ms=_format_precise_ms(block.start_ms), end_ms=_format_precise_ms(block.end_ms), singer=singer, value=block.text, position=position, reverse=reverse, volume=volume, lit=lit, block=_wipe_warning_tooltip(block))
    )


def _wipe_warning_tooltip(block: LineBlock) -> str:
    warning = block.wipe_warning
    if warning is None:
        return ""
    return (
        t("\n\n⚠ 走字受挤压：为给下一句让位，本句在走字完成前退场。\n退场开始：{exit_start_ms}\n完全消失：{hide_ms}\n原走字结束：{end_ms}\n受影响走字：{end_ms2} ms（斜纹区域）\n可缩短入退场动画或调整分页、布局，为本句留出更多时间。", exit_start_ms=_format_precise_ms(warning.exit_start_ms), hide_ms=_format_precise_ms(warning.hide_ms), end_ms=_format_precise_ms(warning.end_ms), end_ms2=warning.end_ms - warning.start_ms)
    )
