"""波形对齐页右栏的「响度」卡片。

卡片只管界面与增益规划：测量由对齐页在后台跑完后通过 :meth:`LoudnessCard.set_measurement`
喂进来，导出与预览从 :meth:`LoudnessCard.gain_plan` 取实际增益。规则本身在
:mod:`krok_helper.audio_loudness`。
"""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import Qt, pyqtSignal as Signal
from PyQt6.QtWidgets import QButtonGroup, QGridLayout, QHBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    DoubleSpinBox,
    PushButton,
    Slider,
    StrongBodyLabel,
)

from krok_helper.alignment.text import bind_text
from krok_helper.audio_loudness import (
    LOUDNESS_AUTO,
    LOUDNESS_MANUAL,
    LOUDNESS_MODES,
    LOUDNESS_OFF,
    MANUAL_GAIN_LIMIT_DB,
    TRACK_AUDIO,
    TRACK_VIDEO,
    GainPlan,
    LoudnessStats,
    adjusted_track,
    format_gain,
    format_lufs,
    format_peak,
    plan_gain,
    reference_track,
)
from krok_helper.theme_workbench import palette as wb_palette, themed as wb_themed
from krok_helper.ui_kit import CardWidget

MEASURE_IDLE = "idle"
MEASURE_RUNNING = "running"
MEASURE_READY = "ready"
MEASURE_FAILED = "failed"

PREVIEW_MIX = "mix"

_SLIDER_STEPS_PER_DB = 10


def _segment_style() -> str:
    p = wb_palette()
    hover_bg = p.accent_subtle_bg
    return (
        "QPushButton {"
        f" background: {p.input_bg}; color: {p.text_primary};"
        f" border: 1px solid {p.input_border}; border-radius: 6px; padding: 5px 10px;"
        "}"
        "QPushButton:hover {"
        f" background: {hover_bg}; border: 1px solid {p.accent_primary}; color: {p.accent_primary};"
        "}"
        "QPushButton:checked {"
        f" background: {p.accent_primary}; color: {p.on_accent}; border: 1px solid {p.accent_primary};"
        "}"
    )


class LoudnessCard(CardWidget):
    #: 影响导出增益的任何改动（模式、手动增益、限幅器、对齐目标、测量结果）。
    planChanged = Signal()
    #: 需要持久化的偏好变了（模式、限幅器）。
    preferencesChanged = Signal()
    #: 试听对象变了。
    previewSoloChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, radius=10)
        self.setObjectName("AlignLoudnessCard")
        wb_themed(self, lambda: (
            "QFrame#AlignLoudnessCard {{"
            " background: {bg}; border: 1px solid {border}; border-radius: 10px;"
            "}}"
            "QFrame#AlignLoudnessCard QLabel {{ background: transparent; border: 0; }}"
            "QFrame#AlignLoudnessCard QCheckBox {{ background: transparent; }}"
        ).format(bg=wb_palette().card_bg, border=wb_palette().card_border))

        self._video_stats: LoudnessStats | None = None
        self._audio_stats: LoudnessStats | None = None
        self._measure_state = MEASURE_IDLE
        self._measure_message = ""
        self._video_target = True
        self._keep_video_audio = False
        self._manual_touched = False
        self._syncing_manual = False

        # Mode and audition controls share columns, including after a language change.
        layout = QGridLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        layout.addWidget(bind_text(StrongBodyLabel(), "响度"), 0, 0)

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons: dict[str, PushButton] = {}
        modes = ((LOUDNESS_OFF, "关闭"), (LOUDNESS_AUTO, "自动"), (LOUDNESS_MANUAL, "手动"))
        for column, (mode, caption) in enumerate(modes, start=1):
            button = bind_text(PushButton(), caption)
            button.setCheckable(True)
            wb_themed(button, _segment_style)
            self._mode_group.addButton(button)
            self._mode_buttons[mode] = button
            button.clicked.connect(lambda _checked=False, value=mode: self._on_mode_clicked(value))
            layout.addWidget(button, 0, column)
            layout.setColumnStretch(column, 1)
        self._mode_buttons[LOUDNESS_OFF].setChecked(True)
        bind_text(self._mode_buttons[LOUDNESS_OFF], "导出时保持原有响度", setter="setToolTip")
        bind_text(self._mode_buttons[LOUDNESS_OFF], "不调整响度", setter="setAccessibleName")

        stats = QGridLayout()
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setHorizontalSpacing(10)
        stats.setVerticalSpacing(2)
        self.video_caption = bind_text(BodyLabel(), "字幕视频音轨")
        self.audio_caption = bind_text(BodyLabel(), "原唱音源")
        self.video_value = BodyLabel("—")
        self.audio_value = BodyLabel("—")
        for label in (self.video_value, self.audio_value):
            label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        stats.addWidget(self.video_caption, 0, 0)
        stats.addWidget(self.video_value, 0, 1)
        stats.addWidget(self.audio_caption, 1, 0)
        stats.addWidget(self.audio_value, 1, 1)
        stats.setColumnStretch(1, 1)
        layout.addLayout(stats, 1, 0, 1, 4)

        self.direction_label = CaptionLabel()
        self.direction_label.setWordWrap(True)
        wb_themed(self.direction_label, lambda: f"color: {wb_palette().text_secondary};")
        layout.addWidget(self.direction_label, 2, 0, 1, 4)

        self.gain_label = StrongBodyLabel()
        self.note_label = CaptionLabel()
        self.note_label.setWordWrap(True)
        self._note_warn = False
        wb_themed(self.note_label, self._note_style)
        summary = QHBoxLayout()
        summary.setSpacing(8)
        summary.addWidget(self.gain_label)
        summary.addWidget(self.note_label, 1)
        layout.addLayout(summary, 3, 0, 1, 4)

        self.manual_widget = QWidget()
        self.manual_widget.setStyleSheet("background: transparent; border: 0;")
        manual_layout = QGridLayout(self.manual_widget)
        manual_layout.setContentsMargins(0, 0, 0, 0)
        manual_layout.setHorizontalSpacing(8)
        manual_layout.setVerticalSpacing(5)
        limit = int(MANUAL_GAIN_LIMIT_DB * _SLIDER_STEPS_PER_DB)
        self.manual_slider = Slider(Qt.Orientation.Horizontal)
        self.manual_slider.setRange(-limit, limit)
        self.manual_slider.setValue(0)
        self.manual_spin = DoubleSpinBox()
        self.manual_spin.setRange(-MANUAL_GAIN_LIMIT_DB, MANUAL_GAIN_LIMIT_DB)
        self.manual_spin.setDecimals(1)
        self.manual_spin.setSingleStep(0.1)
        self.manual_spin.setSuffix(" dB")
        self.manual_spin.setMinimumWidth(120)
        self.manual_slider.valueChanged.connect(self._on_manual_slider_changed)
        self.manual_spin.valueChanged.connect(self._on_manual_spin_changed)
        self.manual_from_auto_button = bind_text(PushButton(), "以自动值为起点")
        self.manual_from_auto_button.clicked.connect(self._apply_auto_gain_to_manual)
        self.manual_reset_button = bind_text(PushButton(), "归零")
        self.manual_reset_button.clicked.connect(lambda: self._set_manual_gain(0.0, touched=True))
        self.limiter_check = bind_text(CheckBox(), "超出峰值上限时使用限幅器")
        bind_text(
            self.limiter_check,
            "不勾选时增益最多加到峰值上限为止；勾选后保留设定的增益，超出部分由限幅器压住（会轻微改变峰值处的波形）。",
            setter="setToolTip",
        )
        self.limiter_check.toggled.connect(self._on_limiter_toggled)
        manual_layout.addWidget(self.manual_slider, 0, 0)
        manual_layout.addWidget(self.manual_spin, 0, 1)
        manual_layout.addWidget(self.manual_from_auto_button, 1, 0)
        manual_layout.addWidget(self.manual_reset_button, 1, 1)
        manual_layout.addWidget(self.limiter_check, 2, 0, 1, 2)
        manual_layout.setColumnStretch(0, 1)
        layout.addWidget(self.manual_widget, 4, 0, 1, 4)

        layout.addWidget(bind_text(BodyLabel(), "试听："), 5, 0)
        self._solo_group = QButtonGroup(self)
        self._solo_group.setExclusive(True)
        self._solo_buttons: dict[str, PushButton] = {}
        sources = ((PREVIEW_MIX, "混合"), (TRACK_VIDEO, "视频音轨"), (TRACK_AUDIO, "原唱音源"))
        for column, (key, caption) in enumerate(sources, start=1):
            button = bind_text(PushButton(), caption)
            button.setCheckable(True)
            wb_themed(button, _segment_style)
            self._solo_group.addButton(button)
            self._solo_buttons[key] = button
            button.clicked.connect(lambda _checked=False: self.previewSoloChanged.emit())
            layout.addWidget(button, 5, column)
        self._solo_buttons[PREVIEW_MIX].setChecked(True)

        self._refresh()

    # ---- inputs from the page ------------------------------------------------

    def set_target(self, *, video_target: bool, keep_video_audio: bool) -> None:
        if (video_target, keep_video_audio) == (self._video_target, self._keep_video_audio):
            return
        self._video_target = video_target
        self._keep_video_audio = keep_video_audio
        if self.mode() == LOUDNESS_MANUAL and self._manual_touched is False:
            self._seed_manual_from_auto()
        self._refresh()
        self.planChanged.emit()

    def set_measurement(
        self,
        video: LoudnessStats | None,
        audio: LoudnessStats | None,
        *,
        state: str,
        message: str = "",
    ) -> None:
        self._video_stats = video
        self._audio_stats = audio
        self._measure_state = state
        self._measure_message = message
        if state == MEASURE_READY and not self._manual_touched:
            self._seed_manual_from_auto()
        self._refresh()
        self.planChanged.emit()

    def reset_for_new_material(self) -> None:
        """换了素材：手动增益跟素材走，清回 0，等新的测量结果。"""
        self._manual_touched = False
        self._set_manual_gain(0.0, touched=False, emit=False)
        self.set_measurement(None, None, state=MEASURE_IDLE)

    def set_mode(self, mode: str) -> None:
        if mode not in LOUDNESS_MODES:
            mode = LOUDNESS_OFF
        self._mode_buttons[mode].setChecked(True)
        self._refresh()

    def set_allow_limiter(self, allowed: bool) -> None:
        self.limiter_check.blockSignals(True)
        self.limiter_check.setChecked(bool(allowed))
        self.limiter_check.blockSignals(False)
        self._refresh()

    # ---- outputs -------------------------------------------------------------

    def mode(self) -> str:
        for mode, button in self._mode_buttons.items():
            if button.isChecked():
                return mode
        return LOUDNESS_OFF

    def allow_limiter(self) -> bool:
        return self.limiter_check.isChecked()

    def manual_gain_db(self) -> float:
        return round(self.manual_spin.value(), 1)

    def measurement_state(self) -> str:
        return self._measure_state

    def measurements(self) -> tuple[LoudnessStats | None, LoudnessStats | None]:
        return self._video_stats, self._audio_stats

    def adjusted_track(self) -> str:
        return adjusted_track(video_target=self._video_target, keep_video_audio=self._keep_video_audio)

    def planner(self) -> Callable[[LoudnessStats | None, LoudnessStats | None], GainPlan]:
        """定格当前设置，返回按（视频, 原唱）测量结果算增益的纯函数 —— 可交给后台线程。"""
        mode, track = self.mode(), self.adjusted_track()
        manual_gain_db, allow_limiter = self.manual_gain_db(), self.allow_limiter()

        def plan(video: LoudnessStats | None, audio: LoudnessStats | None) -> GainPlan:
            by_track = {TRACK_VIDEO: video, TRACK_AUDIO: audio}
            return plan_gain(
                mode,
                track=track,
                adjusted=by_track[track],
                reference=by_track[reference_track(track)],
                manual_gain_db=manual_gain_db,
                allow_limiter=allow_limiter,
            )

        return plan

    def plan_for(self, video: LoudnessStats | None, audio: LoudnessStats | None) -> GainPlan:
        return self.planner()(video, audio)

    def gain_plan(self) -> GainPlan:
        return self.plan_for(self._video_stats, self._audio_stats)

    def needs_measurement(self) -> bool:
        """导出前是否还缺测量结果（关闭模式不需要）。"""
        return self.mode() != LOUDNESS_OFF and (self._video_stats is None or self._audio_stats is None)

    def preview_solo(self) -> str | None:
        for key, button in self._solo_buttons.items():
            if button.isChecked():
                return None if key == PREVIEW_MIX else key
        return None

    # ---- internals -----------------------------------------------------------

    def _auto_gain(self) -> float | None:
        track = self.adjusted_track()
        by_track = {TRACK_VIDEO: self._video_stats, TRACK_AUDIO: self._audio_stats}
        plan = plan_gain(
            LOUDNESS_AUTO, track=track, adjusted=by_track[track], reference=by_track[reference_track(track)],
        )
        return None if plan.unavailable else plan.requested_gain_db

    def _seed_manual_from_auto(self) -> None:
        auto = self._auto_gain()
        if auto is not None:
            self._set_manual_gain(auto, touched=False, emit=False)

    def _apply_auto_gain_to_manual(self) -> None:
        auto = self._auto_gain()
        if auto is not None:
            self._set_manual_gain(auto, touched=True)

    def _set_manual_gain(self, value: float, *, touched: bool, emit: bool = True) -> None:
        value = max(-MANUAL_GAIN_LIMIT_DB, min(MANUAL_GAIN_LIMIT_DB, round(float(value), 1)))
        self._syncing_manual = True
        try:
            self.manual_spin.setValue(value)
            self.manual_slider.setValue(int(round(value * _SLIDER_STEPS_PER_DB)))
        finally:
            self._syncing_manual = False
        if touched:
            self._manual_touched = True
        self._refresh()
        if emit:
            self.planChanged.emit()

    def _on_manual_slider_changed(self, steps: int) -> None:
        if not self._syncing_manual:
            self._set_manual_gain(steps / _SLIDER_STEPS_PER_DB, touched=True)

    def _on_manual_spin_changed(self, value: float) -> None:
        if not self._syncing_manual:
            self._set_manual_gain(value, touched=True)

    def _on_mode_clicked(self, _mode: str) -> None:
        self._refresh()
        self.preferencesChanged.emit()
        self.planChanged.emit()

    def _on_limiter_toggled(self, _checked: bool) -> None:
        self._refresh()
        self.preferencesChanged.emit()
        self.planChanged.emit()

    def _refresh(self) -> None:
        mode = self.mode()
        track = self.adjusted_track()
        self.manual_widget.setVisible(mode == LOUDNESS_MANUAL)
        self.manual_from_auto_button.setEnabled(self._auto_gain() is not None)

        for label, stats in ((self.video_value, self._video_stats), (self.audio_value, self._audio_stats)):
            if stats is None:
                label.setText("—")
            else:
                label.setText(f"{format_lufs(stats.integrated_lufs)} · {format_peak(stats.true_peak_db)}")
        adjusted_font, reference_font = self.video_caption.font(), self.audio_caption.font()
        adjusted_font.setBold(track == TRACK_VIDEO)
        reference_font.setBold(track == TRACK_AUDIO)
        self.video_caption.setFont(adjusted_font)
        self.audio_caption.setFont(reference_font)

        if track == TRACK_VIDEO:
            bind_text(self.direction_label, "调整字幕视频音轨，对齐原唱音源的响度")
        else:
            bind_text(self.direction_label, "调整原唱音源，对齐字幕视频音轨的响度")
        for label in (self.direction_label, self.gain_label, self.note_label):
            label.setVisible(mode != LOUDNESS_OFF)

        plan = self.gain_plan()
        warn = False
        if mode != LOUDNESS_OFF:
            bind_text(self.gain_label, "增益 {gain}", gain=format_gain(plan.gain_db))
            if self._measure_state == MEASURE_RUNNING:
                bind_text(self.note_label, "正在测量响度…")
            elif self._measure_state == MEASURE_FAILED:
                warn = True
                bind_text(self.note_label, "响度测量失败：{message}", message=self._measure_message)
            elif self._measure_state == MEASURE_IDLE:
                bind_text(self.note_label, "生成波形后自动测量响度")
            elif plan.unavailable:
                warn = True
                bind_text(self.note_label, "有音轨测不出响度（可能是静音），导出时不调整")
            elif plan.use_limiter:
                warn = True
                bind_text(
                    self.note_label, "预计峰值 {peak}，超出上限的部分由限幅器处理",
                    peak=format_peak(plan.predicted_peak_db),
                )
            elif plan.limited:
                warn = True
                bind_text(
                    self.note_label, "受峰值上限限制，目标 {requested}，预计峰值 {peak}",
                    requested=format_gain(plan.requested_gain_db), peak=format_peak(plan.predicted_peak_db),
                )
            else:
                bind_text(self.note_label, "预计峰值 {peak}", peak=format_peak(plan.predicted_peak_db))
        if warn != self._note_warn:
            self._note_warn = warn
            self.note_label.setStyleSheet(self._note_style())

    def _note_style(self) -> str:
        color = "#D97706" if self._note_warn else wb_palette().text_secondary
        return f"color: {color}; background: transparent; border: 0;"
