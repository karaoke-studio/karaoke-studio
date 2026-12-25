"""特效页主体：舞台播放一行歌词，演出轨选择特效，下面只显示选中特效的设置。

顶部可以切换编辑范围：全部歌词改全局样式，选中的行只改歌词列表里选中的那几行。
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QSignalBlocker, QTimer, pyqtSignal
from PyQt6.QtWidgets import QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from krok_helper.subtitle_render.domain.models import TITLE_SCHEME_NAME
from krok_helper.subtitle_render.domain.timing import (
    ENTRY_PARTICLE_ANIMS, EXIT_PARTICLE_ANIMS, TimingTrack, visual_direction_field,
)
from ..controls.effect_fields import EffectSection
from ..controls.effect_jump import EffectJumpBar
from ..controls.effect_stage import EffectStage
from ..controls.effect_track import EffectState, EffectTrack
from ..controls.skia_thumbnail_service import SkiaThumbnailService
from ..controls.stage_lyrics import StageLyric, has_lyric, line_lyric, line_text, sample_lyric
from ..text import bind, t
from .effect_lines import EffectScopeBar, LineEffectEditor
from .post_filter_stack import POST_FILTER_TRIGGER_OPTIONS, post_filter_stack_label

# 入场和退场共用一组粒子设置，唱字和扫字线各有自己的一组。
PARTICLE_TARGETS = {"entry": "anim", "exit": "anim", "sing": "sing", "scanline": "scanline"}
_CHOICE_DEFAULTS = {"entry": "fade", "exit": "fade"}
_PINNED_SHARE = .36
"""舞台停在顶端时占可视高度的比例。"""
_SETTINGS_ROOM = 120
"""连这点高度都留不出来时不固定，否则看不到设置。"""
_PIN_GAP = 6
_NONE = (None, "", "none")


class EffectBoard(QWidget):
    """只搬动控件和切换显示，参数仍由属性面板原来的入口写入。"""

    currentChanged = pyqtSignal(str)

    def __init__(self, host: Any, sections: dict[str, EffectSection], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self.sections = sections
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.scope_bar = EffectScopeBar(self)
        self.scope_bar.scopeChanged.connect(self._on_scope_changed)
        root.addWidget(self.scope_bar)
        # 设置较长时舞台跟着停在页面顶端，所以不交给布局，只在布局里占位。
        self._stage_slot = QWidget(self)
        self._stage_slot.hide()
        root.addWidget(self._stage_slot)
        self.stage: EffectStage | None = None
        self.track = EffectTrack(self)
        root.addWidget(self.track)
        self.jump = EffectJumpBar(self.track, self)
        self.jump.jumped.connect(self._reveal_later)
        self.jump.topRequested.connect(lambda: self._scroll_to(0))
        self._scroll_motion: QPropertyAnimation | None = None
        for section in sections.values():
            section.hide()
            root.addWidget(section)

        # 入场和退场没有单独的开关字段，关闭就是选「无」；再打开时恢复刚才的选择。
        self._choices = {"entry": host._entry_anim_combo, "exit": host._exit_anim_combo}
        self._last_choice: dict[str, str] = {}
        for key, combo in self._choices.items():
            sections[key].header_switch.toggled.connect(lambda on, name=key: self._switch_choice(name, on))
            combo.currentIndexChanged.connect(self.refresh)
        for combo in (
            host._karaoke_anim_combo, host._reverse_karaoke_anim_combo, host._fx_sing_combo,
            host._section_head_anim_combo, host._section_tail_anim_combo,
            host._scanline_shape_combo, host._scanline_effect_combo,
            host._lit_style_combo, host._line_band_preset_combo,
        ):
            combo.currentIndexChanged.connect(self.refresh)
        for check in (
            host._section_edge_check, host._stroke_flash_check, host._scanline_enabled_switch,
            host._volume_enabled_switch, host._lit_enabled_switch, host._line_band_enabled_switch,
            host._post_filter_enabled_switch,
        ):
            check.toggled.connect(self.refresh)
        for control in (host._stroke_flash_strength, host._volume_column_count_spin, host._lit_number_spin):
            control.valueChanged.connect(self.refresh)
        host._post_filter_stack.filtersChanged.connect(self.refresh)

        self.lines = LineEffectEditor(host, self)
        self.lines.changed.connect(self._refresh_lines)
        self.lines.edited.connect(host.lineEffectsEdited)
        self.scope_bar.followRequested.connect(self.lines.follow_all)

        self._track: TimingTrack | None = None
        # 只影响舞台看什么，不写进工程：样句用哪个角色，选中多行时看哪一行。
        self._sample_role = ""
        self._picked_row: int | None = None
        host.roleReferencesRemapped.connect(self._on_role_remapped)

        self._current = ""
        self._follows_scroll = False
        self.track.selected.connect(self.select)
        if SkiaThumbnailService.enabled():
            self._add_stage(EffectStage(self))
        self.track.set_current("entry")

    # ------------------------------------------------------------------ 编辑范围

    def scope(self) -> str:
        return self.scope_bar.scope()

    def set_scope(self, scope: str) -> None:
        """``all`` 改全部歌词，``lines`` 只改选中的行。"""
        self.scope_bar.pill.setCurrentItem(scope)

    def set_lines(self, rows: tuple, effects: tuple, track: TimingTrack | None = None) -> None:
        """歌词列表里选中的行，它们现在的逐行设置，以及所在的歌词。"""
        self._track = track
        if self._picked_row not in rows:
            self._picked_row = None
        shown = bool(self.lines.rows)
        self.lines.set_lines(rows, effects)
        self.refresh_lyrics()
        if shown != bool(rows):
            self._on_scope_changed()

    def refresh_lyrics(self) -> None:
        """歌词可能就地改过：文字、角色、布局或时间。"""
        rows = self.lines.rows
        single = len(rows) == 1 and self._track is not None and has_lyric(self._track, rows[0])
        self.scope_bar.set_lines(rows, line_text(self._track, rows[0]) if single else "")
        self._sync_stage()

    def _editing_lines(self) -> bool:
        return self.scope() == "lines" and bool(self.lines.rows)

    def _on_scope_changed(self, *_args) -> None:
        lines = self.scope() == "lines"
        self.scope_bar.sync_scope()
        band = self.track.tiles["line_band"]
        band.setEnabled(not lines)
        if lines and self._current == "line_band":
            self.track.set_current("entry")
        empty = lines and not self.lines.rows
        self.track.setVisible(not empty)
        if self.stage is not None:
            self.stage.setVisible(not empty)
            self._stage_slot.setVisible(not empty)
        self.refresh()
        self._show_section()

    def _show_section(self) -> None:
        """只显示正在编辑的那一块。"""
        lines = self.scope() == "lines"
        shown = None
        if not lines:
            shown = self.sections.get(self._current)
        elif self._editing_lines():
            shown = self.lines.sections.get(self._current)
        for section in (*self.sections.values(), *self.lines.sections.values()):
            if section is not shown:
                section.hide()
        if shown is not None:
            if shown.isHidden():
                # 先按现在的宽度排好再显示，切换时不会闪一下旧的高度。
                shown.resize(self.width(), shown.height())
                shown.arrange()
            shown.show()

    def _refresh_lines(self) -> None:
        if not self._editing_lines() or not self._current:
            return
        states = self._states()
        self.lines.refresh(self._current, states[self._current])
        shown = self.lines.states()
        filters = self.lines.style()
        shown["post_filter"] = shown["post_filter"]._replace(
            span=self._post_filter_span(filters.post_filters) if shown["post_filter"].on else None)
        shown["line_band"] = states["line_band"]._replace(value=t("跟随全局"), own=False)
        self.track.set_states(shown)
        bind(self.track.tiles["line_band"].setToolTip, "行背景带只能对全部歌词设置")
        self.scope_bar.sync(self.lines.follows_all())
        self._sync_stage()

    # ------------------------------------------------------------------ 舞台

    def _add_stage(self, stage: EffectStage) -> None:
        self.stage = stage
        self._stage_slot.show()
        stage.set_source(self.stage_lyric)
        stage.picker.picked.connect(self._on_stage_picked)
        self._host.styleChanged.connect(self._sync_stage)

    def _sync_stage(self, *_args) -> None:
        if self.stage is None:
            return
        rows = self.preview_rows()
        if rows:
            self.stage.picker.show_lines([(row, line_text(self._track, row)) for row in rows], self.preview_row())
        elif self._editing_lines():
            self.stage.picker.hide()
        else:
            self.stage.picker.show_styles(self._sample_roles(), self._sample_role)
        self.stage.refresh()

    def preview_rows(self) -> list[int]:
        """选中的行里有歌词、能在舞台上播放的那些。"""
        if not self._editing_lines() or self._track is None:
            return []
        return [row for row in self.lines.rows if has_lyric(self._track, row)]

    def preview_row(self) -> int | None:
        """舞台正在播放的行：默认是选中的第一行。"""
        rows = self.preview_rows()
        return self._picked_row if self._picked_row in rows else next(iter(rows), None)

    def _sample_roles(self) -> list[str]:
        roles = [name for name in self._host._role_controller.names if name != TITLE_SCHEME_NAME]
        if self._sample_role not in roles:
            self._sample_role = ""
        return roles

    def stage_lyric(self) -> tuple[StageLyric, int]:
        """舞台现在该播放什么，以及成片高度。"""
        height = getattr(self._host, "_output_height", 1080)
        row = self.preview_row()
        if row is not None:
            effects = self.lines.effects[self.lines.rows.index(row)]
            return line_lyric(self._host._style, self._track, row, effects), height
        if self._editing_lines():  # 选中的都是空行
            return sample_lyric(self.lines.style(), reverse=self.lines.effects[0].wipe_reverse), height
        return sample_lyric(self._host._style, self._sample_role), height

    def _on_stage_picked(self, choice) -> None:
        if self._editing_lines():
            self._picked_row = choice
        else:
            self._sample_role = choice
        self._sync_stage()

    def _on_role_remapped(self, old: str, new: object) -> None:
        if self._sample_role == old:
            self._sample_role = str(new or "")

    def _place_pinned(self, *_args) -> None:
        """向下滚动后，舞台停在顶端；演出轨也滚出去时，舞台下面换成一排特效名。"""
        area = self._scroll_area()
        room = area.viewport().height() if area is not None else 0
        view_top = -self.mapTo(area.viewport(), QPoint(0, 0)).y() if area is not None else 0
        bottom = view_top
        if self.stage is not None:
            slot = self._stage_slot
            top, height = slot.y(), slot.height()
            passed = view_top - top
            smallest = min(self.stage.COMPACT_HEIGHT, height)
            # 窗口不高时边滚边裁掉歌词上下的空白，大半高度仍留给设置。
            if passed > 0 and room >= smallest + _SETTINGS_ROOM:
                height = max(height - passed, min(max(smallest, round(room * _PINNED_SHARE)), height))
                top = min(top + passed, self.height() - height)
            self.stage.setGeometry(slot.x(), top, slot.width(), height)
            self.stage.raise_()
            if not self.stage.isHidden():
                bottom = max(bottom, top + height)
        gap = _PIN_GAP if bottom > view_top else 0
        height = gap + self.jump.height_for(self.width())
        # 入场到退场那两排滚到这一排要占的位置时就换过来，不等整个演出轨都滚走。
        shown = (area is not None and not self.track.isHidden()
                 and self.track.y() + self.track.tiles["line_band"].y() <= bottom + height
                 and room >= bottom - view_top + height + _SETTINGS_ROOM / 2)
        if shown:
            self.jump.pin(min(bottom, self.height() - height), self.width(), gap)
        self.jump.setVisible(shown)

    def _reveal_later(self) -> None:
        """换特效后设置区长短变了，等排好再滚到它的开头。"""
        QTimer.singleShot(0, self._reveal_section)

    def _reveal_section(self) -> None:
        area = self._scroll_area()
        section = next((section for section in (*self.sections.values(), *self.lines.sections.values())
                        if not section.isHidden()), None)
        if area is None or section is None:
            return
        self.layout().activate()
        area.widget().layout().activate()
        page_y = section.mapTo(area.widget(), QPoint(0, 0)).y()
        for _ in range(3):  # 滚动后舞台会变矮、特效名会出现，顶端占的高度要重新算
            view_top = -self.mapTo(area.viewport(), QPoint(0, 0)).y()
            pinned = [widget.geometry().bottom() + 1 - view_top
                      for widget in (self.stage, self.jump) if widget is not None and not widget.isHidden()]
            area.verticalScrollBar().setValue(page_y - max(pinned, default=0) - self.layout().spacing())

    def _scroll_to(self, value: int) -> None:
        area = self._scroll_area()
        if area is None:
            return
        if self._scroll_motion is None:
            self._scroll_motion = QPropertyAnimation(area.verticalScrollBar(), b"value", self)
            self._scroll_motion.setDuration(180)
            self._scroll_motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_motion.stop()
        self._scroll_motion.setStartValue(area.verticalScrollBar().value())
        self._scroll_motion.setEndValue(value)
        self._scroll_motion.start()

    def _scroll_area(self) -> QScrollArea | None:
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        return parent

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        area = self._scroll_area()
        if area is not None and not self._follows_scroll:
            self._follows_scroll = True
            area.verticalScrollBar().valueChanged.connect(self._place_pinned)
            area.viewport().installEventFilter(self)
            self._stage_slot.installEventFilter(self)
            self.track.installEventFilter(self)
        self._place_pinned()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        # 除了占位的这一格，页面自己的可视区变高变矮也要重新算。
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            self._place_pinned()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.stage is not None:
            self._stage_slot.setFixedHeight(self.stage.height_for(self.width()))
        self._place_pinned()

    def current(self) -> str:
        return self._current

    def select(self, key: str) -> None:
        """切换正在编辑的特效。"""
        if key == self._current:
            return
        self._current = key
        self.track.set_current(key)
        target = PARTICLE_TARGETS.get(key)
        if target is not None:
            # 参数控件只有一份，先换成目标特效的值，再搬过去。
            self._host._on_fx_target_changed(target)
        self.refresh()
        self._show_section()
        if self.stage is not None:
            self.stage.set_effect(key)
        self.currentChanged.emit(key)

    def _switch_choice(self, key: str, on: bool) -> None:
        combo = self._choices[key]
        value = self._last_choice.get(key, _CHOICE_DEFAULTS[key]) if on else "none"
        combo.setCurrentIndex(max(0, combo.findData(value)))

    def refresh(self, *_args) -> None:
        """工程回填会屏蔽控件信号，回填结束后由属性面板再调用一次。"""
        counts = self._line_counts()
        self._sync_choice_switches()
        self._place_edges()
        self._place_directions()
        self._place_particles(counts)
        self._sync_sing(counts)
        if self._editing_lines():
            self._refresh_lines()
        else:
            self.track.set_states(self._states())
            self._sync_stage()
        self.jump.sync()
        self._place_pinned()
        for key, section in self.sections.items():
            count = counts.get(key, 0)
            # 逐行设置优先于这里的值，先说清楚哪些行不会跟着变。
            bind(section.note.setText, "{count} 行歌词单独设置" if count else "", count=count)

    def _line_counts(self) -> dict[str, int]:
        counter = getattr(self._host, "_effect_override_counts", None)
        return counter() if callable(counter) else {}

    def _sync_choice_switches(self) -> None:
        for key, combo in self._choices.items():
            value = combo.currentData()
            on = value not in _NONE
            if on:
                self._last_choice[key] = value
            switch = self.sections[key].header_switch
            with QSignalBlocker(switch):
                switch.setChecked(on)
            switch.update()

    def _place_edges(self) -> None:
        """段首段尾的开关由入场和退场共用，收在「更多」里；用上时在收起的标题旁写明选了什么。"""
        host = self._host
        if self._current in ("entry", "exit"):
            self._move(host._section_edge_group, host._edge_slots[self._current])
        separate = host._section_edge_check.isChecked()
        for key, field, combo in (("entry", host._section_head_field, host._section_head_anim_combo),
                                  ("exit", host._section_tail_field, host._section_tail_anim_combo)):
            shown = separate and self._current == key
            field.setVisible(shown)
            combo.variant_field.setVisible(shown and combo.variant_field.has_choices())
            self.sections[key].more.set_summary(
                f"{field.label.text()} · {combo.currentText()}" if separate else "")
        host._section_edge_both_check.setVisible(separate)

    def _place_directions(self) -> None:
        """方向紧跟用到它的动画；只有段首段尾用到时，就显示在段首段尾那一组。"""
        host = self._host
        separate = host._section_edge_check.isChecked()
        for key, combo, edge_combo in (
            ("entry", host._entry_anim_combo, host._section_head_anim_combo),
            ("exit", host._exit_anim_combo, host._section_tail_anim_combo),
        ):
            is_entry = key == "entry"
            main = visual_direction_field(combo.currentData(), is_entry)
            edge = visual_direction_field(edge_combo.currentData(), is_entry) if separate else None
            style_grid = self.sections[key].groups["样式"].fields
            edge_grid = host._section_edge_group.fields
            for kind in ("wind_dissolve", "burn_erosion"):
                name = visual_direction_field(kind, is_entry)
                field = host._animation_direction_fields[name]
                target, other = (edge_grid, style_grid) if name == edge and name != main else (style_grid, edge_grid)
                if not target.has_widget(field):
                    other.take_widget(field)
                    target.add_widget(field)
                field.setVisible(name == main or (name == edge and self._current == key))

    def _place_particles(self, counts: dict[str, int]) -> None:
        host = self._host
        separate = host._section_edge_check.isChecked()

        def uses(combo, animations) -> bool:
            return combo.currentData() in animations

        entry = uses(host._entry_anim_combo, ENTRY_PARTICLE_ANIMS) or (
            separate and uses(host._section_head_anim_combo, ENTRY_PARTICLE_ANIMS))
        exit_ = uses(host._exit_anim_combo, EXIT_PARTICLE_ANIMS) or (
            separate and uses(host._section_tail_anim_combo, EXIT_PARTICLE_ANIMS))
        # 逐行只能选样式，颜色和大小仍取这里的值，所以有行单独设置时也要能找到。
        needed = {
            "entry": entry or bool(counts.get("entry")),
            "exit": exit_ or bool(counts.get("exit")),
            "sing": host._fx_sing_combo.currentData() not in _NONE or bool(counts.get("sing_fx")),
            "scanline": host._scanline_effect_combo.currentData() not in _NONE,
        }
        if self._current not in needed:
            return
        slot = host._particle_slots[self._current]
        self._move(host._particle_group, slot)
        host._particle_group.setVisible(needed[self._current])
        host._particle_shared_note.setVisible(PARTICLE_TARGETS[self._current] == "anim")
        host._sync_fx_life_fields()

    def _sync_sing(self, counts: dict[str, int]) -> None:
        """只显示当前动画使用的参数，逐行设置仍使用全局强度。"""
        host = self._host
        modes = (host._karaoke_anim_combo.currentData(), host._reverse_karaoke_anim_combo.currentData())
        host._zoom_group.setVisible("zoom_pulse" in modes or bool(counts.get("zoom_pulse")))
        host._pudding_group.setVisible("pudding_sing" in modes or bool(counts.get("pudding_sing")))
        for field in host._stroke_flash_fields:
            field.setVisible(host._stroke_flash_check.isChecked() or bool(counts.get("flash")))

    @staticmethod
    def _move(widget: QWidget, slot: QVBoxLayout) -> None:
        if slot.indexOf(widget) < 0:
            slot.addWidget(widget)

    def _states(self) -> dict[str, EffectState]:
        """格子上的文字直接取控件当前显示的内容，语言切换后自然一致。"""
        host = self._host

        def choice(combo) -> EffectState:
            on = combo.currentData() not in _NONE
            return EffectState(on, combo.currentText() if on else "")

        def switched(switch, value: str) -> EffectState:
            return EffectState(switch.isChecked(), value if switch.isChecked() else "")

        sing = [host._karaoke_anim_combo.currentText()]
        if host._reverse_karaoke_anim_combo.currentData() not in (None, "inherit"):
            sing.append(t("反向 {effect}", effect=host._reverse_karaoke_anim_combo.currentText()))
        if host._stroke_flash_check.isChecked():
            sing.append(f"{t('唱字闪光')} {host._stroke_flash_strength.value()}%")
        if host._fx_sing_combo.currentData() not in _NONE:
            sing.append(host._fx_sing_combo.currentText())
        if len(sing) > 1 and host._karaoke_anim_combo.currentData() in _NONE:
            sing.pop(0)  # 有别的内容时不必再写「无」
        scanline = host._scanline_shape_combo.currentText()
        if host._scanline_effect_combo.currentData() not in _NONE:
            scanline += " · " + host._scanline_effect_combo.currentText()
        return {
            "post_filter": self._post_filter_state(),
            "volume": switched(host._volume_enabled_switch,
                               t("{count} 根柱", count=host._volume_column_count_spin.value())),
            "lit": switched(host._lit_enabled_switch, t(
                "{count} 个 · {shape}", count=host._lit_number_spin.value(),
                shape=host._lit_style_combo.currentText())),
            "entry": choice(host._entry_anim_combo),
            "exit": choice(host._exit_anim_combo),
            "sing": EffectState(True, "\n".join(sing)),
            "scanline": switched(host._scanline_enabled_switch, scanline),
            "line_band": switched(host._line_band_enabled_switch, host._line_band_preset_combo.currentText()),
        }

    def _post_filter_state(self) -> EffectState:
        host = self._host
        filters = [entry for entry in host._post_filter_stack.filters() if entry.enabled]
        if not (filters and host._post_filter_enabled_switch.isChecked()):
            return EffectState(False, "")
        label = post_filter_stack_label(filters)
        span = self._post_filter_span(filters)
        if span is not None:
            names = {trigger: name for name, trigger in POST_FILTER_TRIGGER_OPTIONS}
            label += " · " + t(names[filters[0].trigger])
        return EffectState(True, label, span)

    @staticmethod
    def _post_filter_span(filters) -> tuple[float, float] | None:
        """格子的长度就是滤镜生效的阶段；几种时机混用时按整句显示。"""
        triggers = {entry.trigger for entry in filters if entry.enabled}
        return {"singing": (2, 3), "transition": (0, 4)}.get(triggers.pop() if len(triggers) == 1 else "")
