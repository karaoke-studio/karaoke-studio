"""前黑/后黑编辑器。用成片时间线显示两个独立片段的实际影响。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FIF, LineEdit, PushButton

from ....domain.background import BackgroundSource, normalize_sequence_fps
from ....domain.roll import (
    ROLL_FILL_LABELS,
    ROLL_MAIN_TRANSITION_LABELS,
    RollSegmentConfig,
    RollTimelinePlan,
    build_roll_timeline,
    format_roll_source_duration,
    roll_transition_interval,
)
from ...render_text import render_text
from ..controls.inputs import NoWheelSpinBox, WheelFocusedComboBox
from ..controls.layout import compact_property_control, plain_property_card
from ..controls.roll_widgets import AdaptiveRow, AuditionBar, RollDurationSpin, RollTile, clock, note, tool
from ..controls.widgets import ToggleSwitch, subgroup_label
from ..text import add_choice, bind, caption, icon_tip, t
from .registry import finish_construction


@dataclass(frozen=True)
class RollContext:
    plan: RollTimelinePlan
    background: BackgroundSource
    ffmpeg_dir: Path | None = None
    first_lyric_ms: int | None = None
    can_undo: bool = False
    can_redo: bool = False
    titles_at_risk: int = 0


_KINDS = {"solid": "纯色", "video": "视频", "image": "图片 / 动图", "image_sequence": "图片序列"}
_EDGES = {
    "pre": {"self": "前黑开场", "main": "前黑 → 正片"},
    "post": {"main": "正片 → 后黑", "self": "后黑收尾"},
}
_FADES = {
    "pre": {"black": "从黑淡入", "white": "从白淡入", "none": "无"},
    "post": {"black": "淡出至黑", "white": "淡出至白", "none": "无"},
}


def _combo(parent, label, choices):
    combo = WheelFocusedComboBox(parent)
    compact_property_control(combo)
    bind(combo.setAccessibleName, label)
    for key, text in choices.items():
        add_choice(combo, text, userData=key)
    return combo


def _path(parent, label):
    edit = LineEdit(parent)
    edit.setReadOnly(True)
    compact_property_control(edit)
    bind(edit.setAccessibleName, label)
    return edit


class _Board(QFrame):
    def __init__(self, editor):
        super().__init__(editor.host._section_parent)
        self.editor = editor

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self.editor.refresh()

    def hideEvent(self, event):  # noqa: N802
        self.editor.stop_preview()
        super().hideEvent(event)


class _CurrentPageStack(QWidget):
    """Use a single visible page so hidden, wrapped rows never reserve space."""

    def __init__(self, parent):
        super().__init__(parent)
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.index = 0

    def addWidget(self, page):  # noqa: N802
        self.column.addWidget(page)
        page.setVisible(self.column.count() == 1)

    def currentIndex(self):  # noqa: N802
        return self.index

    def currentWidget(self):  # noqa: N802
        return self.column.itemAt(self.index).widget()

    def setCurrentIndex(self, index):  # noqa: N802
        if index != self.index:
            self.currentWidget().hide()
            self.index = index
            self.currentWidget().show()


class RollsPropertyPageBuilder:
    def __init__(self, host, *, color_button_factory):
        self.host = host
        self.color_button = color_button_factory
        self.provider = self.player = self.board = None
        self.selected = "pre"
        self.tiles = {}
        self.configs = {}
        self.status = {}
        self.full_length = {}
        self.usage = {}
        self.fps = {}
        self.choose_audio = {}
        self.remove_audio = {}
        self.preview = {}
        self.limits = {}
        self.bars = {}

    def make_rolls_section(self, *, incremental=False):
        steps = self._make_rolls_section_steps()
        return steps if incremental else finish_construction(steps)

    def _make_rolls_section_steps(self):
        host = self.host
        board = _Board(self)
        layout = QVBoxLayout(board)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        timeline = QHBoxLayout()
        timeline.setSpacing(6)
        for key in ("pre", "main", "post"):
            tile = self.tiles[key] = RollTile(key, board)
            timeline.addWidget(tile, 3 if key == "main" else 4)
            if key != "main":
                tile.selected.connect(host._on_roll_segment_pill_changed)
                host._roll_enabled_switches[key] = tile.toggle
                tile.toggle.toggled.connect(lambda value, k=key: self._change(k, enabled=value))
        layout.addLayout(timeline)
        actions = QHBoxLayout()
        actions.setSpacing(3)
        self.summary = note(board)
        actions.addWidget(self.summary, 1)
        self.undo = tool(FIF.LEFT_ARROW, "撤销", host.undoRequested.emit, board)
        self.redo = tool(FIF.RIGHT_ARROW, "重做", host.redoRequested.emit, board)
        actions.addWidget(self.undo)
        actions.addWidget(self.redo)
        actions.addWidget(tool(FIF.SETTING, "新建前黑/后黑的默认值", host.rollDefaultsRequested.emit, board))
        layout.addLayout(actions)
        yield
        stack = host._roll_segment_stack = _CurrentPageStack(board)
        for key in _EDGES:
            page = QWidget(stack)
            column = QVBoxLayout(page)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(10)
            column.addWidget(self._timing(key, page))
            cards = AdaptiveRow(page, 680, spacing=10)
            cards.row.addWidget(self._media(key, cards), 1)
            yield
            cards.row.addWidget(self._transitions(key, cards), 1)
            column.addWidget(cards)
            stack.addWidget(page)
            yield
        layout.addWidget(stack)
        self.board = board
        self.select("pre")
        self.sync(None, None)
        return board

    def _change(self, key, **fields):
        if not self.host._syncing:
            self.host.rollConfigChanged.emit(key, fields)

    def select(self, key):
        if key != self.selected:
            self.stop_preview()
        self.selected = key
        for segment in _EDGES:
            self.tiles[segment].select(segment == key)
        self.host._roll_segment_stack.setCurrentIndex(int(key == "post"))

    def _timing(self, key, parent):
        card, layout = plain_property_card(parent)
        header = AdaptiveRow(card, 0)
        duration = QHBoxLayout()
        title = "前黑时长" if key == "pre" else "后黑时长"
        duration.addWidget(subgroup_label(title))
        spin = self.host._roll_duration_spins[key] = RollDurationSpin(card)
        spin.setSymbolVisible(False)
        spin.setDecimals(3)
        spin.setRange(0, 36_000)
        spin.setSingleStep(0.001)
        spin.setSuffix(" s")
        spin.setKeyboardTracking(False)
        compact_property_control(spin)
        spin.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        spin.setFixedWidth(118)
        bind(spin.setAccessibleName, title)
        bind(spin.setToolTip, "时长为 0 时，此段不计入成片。")
        spin.valueChanged.connect(lambda value: self._change(key, duration_ms=round(value * 1000)))
        duration.addWidget(spin)
        duration.addStretch()
        header.row.addLayout(duration, 1)
        if key == "pre":
            offset = QHBoxLayout()
            toggle = self.host._roll_auto_offset_switch = ToggleSwitch(card)
            toggle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            bind(toggle.setAccessibleName, "歌词跟随正片")
            bind(toggle.setToolTip, "主轴和副轴歌词一起后移，标题单独跟随正片。")
            toggle.toggled.connect(lambda checked: self._change(key, auto_offset_subtitles=checked))
            offset.addWidget(caption(QLabel("歌词跟随正片", card)))
            offset.addWidget(toggle)
            header.row.addLayout(offset)
            header.breakpoint = lambda: duration.minimumSize().width() + offset.minimumSize().width() + 20
        layout.addWidget(header)
        self.status[key] = note(card)
        layout.addWidget(self.status[key])
        return card

    def _media(self, key, parent):
        host = self.host
        card, layout = plain_property_card(parent)
        layout.addWidget(subgroup_label("画面与声音"))
        sources = AdaptiveRow(card, 294)
        row = sources.row
        kind = host._roll_kind_combos[key] = _combo(card, "画面来源", _KINDS)
        kind.currentIndexChanged.connect(lambda: host._on_roll_kind_pill_changed(key, kind.currentData()))
        row.addWidget(kind, 1)
        fill = host._roll_fill_combos[key] = _combo(card, "背景填充风格", ROLL_FILL_LABELS)
        fill.currentIndexChanged.connect(lambda: self._change(key, fill=fill.currentData()))
        row.addWidget(fill, 1)
        layout.addWidget(sources)
        stack = host._roll_kind_stacks[key] = _CurrentPageStack(card)
        stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Maximum)
        host._roll_path_edits[key] = {}
        for name in _KINDS:
            stack.addWidget(self._detail(key, name, stack))
        layout.addWidget(stack)
        self.usage[key] = note(card)
        self.full_length[key] = caption(PushButton("用素材全长", card))
        self.full_length[key].clicked.connect(
            lambda: self._change(key, duration_ms=self.configs[key].source_duration_ms)
        )
        usage = QHBoxLayout()
        usage.addWidget(self.usage[key], 1)
        usage.addWidget(self.full_length[key])
        layout.addLayout(usage)
        audio = host._roll_audio_edits[key] = _path(card, "声音来源")
        sound = QHBoxLayout()
        sound.addWidget(caption(QLabel("声音", card)))
        sound.addWidget(audio, 1)
        browse = self.choose_audio[key] = PushButton(card)
        browse.clicked.connect(lambda: host.rollAudioBrowseRequested.emit(key))
        sound.addWidget(browse)
        remove = self.remove_audio[key] = tool(
            FIF.DELETE, "移除替代音频", lambda: host.rollAudioClearRequested.emit(key), card,
        )
        sound.addWidget(remove)
        layout.addLayout(sound)
        layout.addStretch()
        return card

    def _detail(self, key, kind, parent):
        host = self.host
        if kind == "solid":
            button = host._roll_solid_buttons[key] = self.color_button("#000000", parent)
            button.clicked.connect(lambda: host.rollSolidColorDialogRequested.emit(key))
            button.colorEntered.connect(lambda color: self._change(key, solid_color=color))
            button.screenPickRequested.connect(lambda: host._begin_screen_color_pick(
                button, lambda color: self._change(key, solid_color=color.name()),
            ))
            return button
        page = QWidget(parent)
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        row = QHBoxLayout()
        path = host._roll_path_edits[key][kind] = _path(page, _KINDS[kind])
        bind(path.setPlaceholderText, "选择素材…")
        row.addWidget(path, 1)
        if kind == "image_sequence":
            fps = self.fps[key] = PushButton(page)
            icon_tip(fps, "设置图片序列帧率")
            fps.clicked.connect(lambda: host.rollSequenceFpsRequested.emit(key))
            row.addWidget(fps)
        row.addWidget(tool(FIF.FOLDER, "更换素材", lambda: host.rollBrowseRequested.emit(key, kind), page))
        column.addLayout(row)
        hint = host._roll_duration_hints[key][kind] = note(page)
        column.addWidget(hint)
        return page

    def choose_kind(self, key, kind):
        if self.host._syncing:
            return
        if kind == "solid":
            self._change(key, source_kind=kind)
        else:
            # Keep showing the committed source during the picker and asynchronous probe.
            combo = self.host._roll_kind_combos[key]
            with QSignalBlocker(combo):
                self.host._set_combo_data(combo, self.configs[key].source.kind)
            self.host.rollBrowseRequested.emit(key, kind)

    def _transitions(self, key, parent):
        host = self.host
        card, layout = plain_property_card(parent)
        heading = QHBoxLayout()
        heading.addWidget(subgroup_label("画面转场"))
        description = note(card)
        bind(description.setText, "只影响背景")
        description.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        heading.addWidget(description, 1)
        layout.addLayout(heading)
        for edge, label in _EDGES[key].items():
            main = edge == "main"
            layout.addWidget(caption(QLabel(label, card)))
            controls = AdaptiveRow(card, 300, spacing=6)
            combo = _combo(card, label, ROLL_MAIN_TRANSITION_LABELS if main else _FADES[key])
            spin = NoWheelSpinBox(card)
            spin.setRange(0, 1_800_000)
            spin.setSuffix(" ms")
            spin.setKeyboardTracking(False)
            spin.setSymbolVisible(False)
            compact_property_control(spin)
            spin.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            spin.setFixedWidth(108)
            bind(spin.setAccessibleName, "{edge}时长", edge=t(label))
            bind(spin.setToolTip, "设为 0 可直接切换画面。")
            if main:
                host._roll_main_transition_combos[key] = combo
                host._roll_main_transition_spins[key] = spin
            else:
                host._roll_self_transition_combos[key] = combo
                host._roll_self_transition_spins[key] = spin
            combo.currentIndexChanged.connect(
                lambda _, c=combo, s=spin, e=edge: self._transition_changed(key, e, c, s)
            )
            spin.valueChanged.connect(
                lambda value, e=edge: self._change(key, **{f"{e}_transition_ms": value})
            )
            play = self.preview[key, edge] = tool(
                FIF.PLAY, t("试看{edge}", edge=t(label)),
                lambda e=edge: host.rollPreviewRequested.emit(key, e), card,
            )
            controls.row.addWidget(combo, 1)
            row = QHBoxLayout()
            row.addWidget(spin)
            row.addWidget(play)
            controls.row.addLayout(row)
            layout.addWidget(controls)
            self.limits[key, edge] = note(card)
            layout.addWidget(self.limits[key, edge])
        self.bars[key] = AuditionBar(card)
        layout.addWidget(self.bars[key])
        layout.addStretch()
        return card

    def _transition_changed(self, key, edge, combo, spin):
        spin.setEnabled(combo.currentData() != "none")
        self._change(key, **{f"{edge}_transition_style": combo.currentData()})

    def sync(self, pre, post):
        host = self.host
        previous, host._syncing = host._syncing, True
        try:
            for key, config in (("pre", pre), ("post", post)):
                cfg = self.configs[key] = config.normalized() if config else host._roll_default_config
                host._roll_enabled_switches[key].setChecked(cfg.enabled)
                host._roll_duration_spins[key].setValue(cfg.duration_ms / 1000)
                if key == "pre":
                    host._roll_auto_offset_switch.setChecked(cfg.auto_offset_subtitles)
                self._sync_media(key, cfg)
                host._set_combo_data(host._roll_main_transition_combos[key], cfg.main_transition_style)
                host._set_combo_data(host._roll_self_transition_combos[key], cfg.self_transition_style)
                host._roll_main_transition_spins[key].setValue(cfg.main_transition_ms)
                host._roll_self_transition_spins[key].setValue(cfg.self_transition_ms)
        finally:
            host._syncing = previous
        self.refresh()

    def _sync_media(self, key, cfg):
        host = self.host
        kind = cfg.source.kind
        host._set_combo_data(host._roll_kind_combos[key], kind)
        host._roll_kind_stacks[key].setCurrentIndex(tuple(_KINDS).index(kind))
        host._set_combo_data(host._roll_fill_combos[key], cfg.fill)
        host._roll_fill_combos[key].setVisible(kind != "solid")
        host._roll_solid_buttons[key].set_color(cfg.source.color)
        source_ms = cfg.source_duration_ms if cfg.source.path and kind != "solid" else 0
        for name, edit in host._roll_path_edits[key].items():
            path = cfg.source.path if name == kind else ""
            edit.setText(Path(path).name if path else "")
            edit.setToolTip(path or "")
            edit.setAccessibleDescription(path or "")
            hint = host._roll_duration_hints[key][name]
            duration = (format_roll_source_duration(source_ms, format_message=render_text)
                        if name == kind and source_ms else "")
            bind(hint.setText, duration)
            bind(hint.setToolTip, duration)
            hint.setVisible(bool(duration))
        self.fps[key].setText(f"{normalize_sequence_fps(cfg.source.source_fps)} fps")
        self.full_length[key].setVisible(bool(source_ms) and source_ms != cfg.duration_ms)
        self.full_length[key].setEnabled(source_ms <= 36_000_000)
        self.usage[key].setVisible(bool(source_ms))
        if source_ms:
            if source_ms == cfg.duration_ms:
                usage = t("已使用全长")
            elif source_ms > cfg.duration_ms:
                usage = t("只取前 {seconds:.3f} 秒", seconds=cfg.duration_ms / 1000)
            elif kind == "video":
                usage = t("末帧停留 {seconds:.3f} 秒", seconds=(cfg.duration_ms - source_ms) / 1000)
            else:
                usage = t("循环至片段结束")
            bind(self.usage[key].setText, usage)
        original = kind == "video" and cfg.source_has_audio
        audio = host._roll_audio_edits[key]
        audio.setText(cfg.audio_path or "")
        audio.setToolTip(cfg.audio_path or "")
        bind(audio.setPlaceholderText, "视频原声" if original else "无音频")
        bind(self.choose_audio[key].setText, "替换音频" if original or cfg.audio_path else "添加音频")
        bind(self.choose_audio[key].setAccessibleName, "选择替代音频")
        self.remove_audio[key].setVisible(bool(cfg.audio_path))
        icon_tip(self.remove_audio[key], "恢复视频原声" if original else "移除替代音频")

    def set_context(self, provider, player):
        self.provider, self.player = provider, player
        player.changed.connect(self._update_preview)
        player.positionChanged.connect(self._position)
        self.refresh()

    def refresh(self):
        if self.board is None or not self.board.isVisible():
            return
        if self.provider:
            context = self.provider()
        else:
            plan = build_roll_timeline(self.configs["pre"], self.configs["post"], track_end_ms=0)
            context = RollContext(plan, BackgroundSource())
        plan = self.plan = context.plan
        self.undo.setEnabled(context.can_undo)
        self.redo.setEnabled(context.can_redo)
        bind(self.summary.setText, "正片起点 {start}    成片时长 {total}",
             start=clock(plan.main_start_ms), total=clock(plan.total_ms))
        main = self.tiles["main"]
        main.duration.setText(clock(plan.main_end_ms - plan.main_start_ms))
        main.set_source(context.background, context.ffmpeg_dir)
        main.fit_thumbnail()
        for key, cfg in self.configs.items():
            tile = self.tiles[key]
            tile.set_source(cfg.source, context.ffmpeg_dir)
            active = plan.has_pre if key == "pre" else plan.has_post
            duration = "未生效" if cfg.enabled else "已关闭"
            if active:
                duration = t("{seconds:g} s", seconds=cfg.duration_ms / 1000)
            bind(tile.duration.setText, duration)
            tile.fit_thumbnail()
            bind(self.status[key].setText, self._status(key, cfg, context))
            for edge in _EDGES[key]:
                left, right = roll_transition_interval(plan, key, edge)
                ms = round(right - left)
                requested = getattr(cfg, f"{edge}_transition_ms")
                style = getattr(cfg, f"{edge}_transition_style")
                limit = self.limits[key, edge]
                limit.setVisible(active and style != "none" and (not ms or ms < requested))
                bind(limit.setText, t("实际转场 {ms} ms，已按可用时长缩短。", ms=ms) if ms else "直接切换画面")
                self.preview[key, edge].setEnabled(active)
        self._update_preview()

    @staticmethod
    def _status(key, cfg, context):
        plan = context.plan
        if not cfg.enabled:
            if key == "post":
                return t("正片结束 {time}。后黑已关闭，可提前编辑。", time=clock(plan.main_end_ms))
            return t("此段已关闭。可提前编辑，启用后计入成片。")
        if not cfg.duration_ms:
            return t("时长为 0 时，此段不计入成片。")
        if not cfg.source_ready():
            return t("选择素材后，此段才会计入成片。")
        if key == "post":
            remaining = plan.total_ms - plan.main_end_ms - plan.post_ms
            if remaining > 0:
                return t("后黑从 {start} 开始，结束后还有 {time} 字幕。",
                         start=clock(plan.main_end_ms), time=clock(remaining))
            return t("后黑从 {start} 开始，片尾标题仍以 {end} 为准。",
                     start=clock(plan.main_end_ms), end=clock(plan.content_end_ms))
        first = context.first_lyric_ms
        if first is None:
            shift = t("歌词后移 {seconds:g} 秒", seconds=plan.lyric_shift_ms / 1000) if plan.auto_offset else t("歌词时间不变")
        elif not plan.lyric_shift_ms:
            shift = t("首句保持 {time}", time=clock(first))
        else:
            shift = t("首句 {before} → {after}", before=clock(first), after=clock(first + plan.lyric_shift_ms))
        if context.titles_at_risk:
            return t("{shift}。关闭前黑时，{count} 个标题的起点将移至 0。",
                     shift=shift, count=context.titles_at_risk)
        return shift

    def _update_preview(self):
        if self.board is None or not hasattr(self, "plan"):
            return
        current = self.player.key if self.player else None
        for (key, edge), button in self.preview.items():
            active = current == (key, edge)
            button.setIcon(FIF.CLOSE if active else FIF.PLAY)
            icon_tip(button, "结束试看并返回原位置" if active else t("试看{edge}", edge=t(_EDGES[key][edge])))
        for key, bar in self.bars.items():
            bar.update_player(self.player if current and key == current[0] else None, self.plan)

    def _position(self, ms):
        if self.player.key:
            self.bars[self.player.key[0]].position(ms)

    def stop_preview(self):
        if self.player:
            self.player.stop()
