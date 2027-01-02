"""特效页主体：舞台播放一行歌词，演出轨选择特效，下面只显示选中特效的设置。

顶部可以切换编辑范围，修改全局样式、一个角色或歌词列表里选中的行。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from PyQt6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QSignalBlocker, QTimer, pyqtSignal
from PyQt6.QtWidgets import QFrame, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from krok_helper.subtitle_render.domain.models import TITLE_SCHEME_NAME
from krok_helper.subtitle_render.domain.timing import (
    ENTRY_PARTICLE_ANIMS, EXIT_PARTICLE_ANIMS, TimingTrack, visual_direction_field,
)
from krok_helper.subtitle_render.engine.layout.display.section_edges import apply_section_edge_animation
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.settings.preferences import EffectViewPreferences
from ..controls.effect_fields import EffectSection
from ..controls.effect_jump import EffectJumpBar
from ..controls.effect_stage import EffectStage
from ..controls.effect_track import EffectState, EffectTrack
from ..controls.skia_thumbnail_service import SkiaThumbnailService
from ..controls.stage_lyrics import StageLyric, has_lyric, line_lyric, line_text, sample_lyric
from ..text import bind, t
from .cell_effects import ImageFields, MotionFields, WipeShineField, wave_field
from .effect_lines import EffectScopeBar, LineEffectEditor
from .effect_roles import RoleEffectEditor
from .post_filter_stack import POST_FILTER_TRIGGER_OPTIONS, post_filter_stack_label

# 入场和退场共用一组粒子设置，唱字和扫字线各有自己的一组。
PARTICLE_TARGETS = {"entry": "anim", "exit": "anim", "sing": "sing", "scanline": "scanline"}
_CHOICE_DEFAULTS = {"entry": "fade", "exit": "fade"}
_SIDE_BY_SIDE_WIDTH = 1040
"""按属性面板的可用宽度判断，给舞台和演出轨各留约 500 像素。"""
_LARGE_HEIGHT = EffectStage.height_for(_SIDE_BY_SIDE_WIDTH)
_SETTINGS_ROOM = 120
"""连这点高度都留不出来时不固定，否则看不到设置。"""
_PIN_GAP = 6
_NONE = (None, "", "none")


class EffectBoard(QWidget):
    """只搬动控件和切换显示，参数仍由属性面板原来的入口写入。"""

    currentChanged = pyqtSignal(str)
    presetTargetChanged = pyqtSignal(object, bool)

    def __init__(self, host: Any, sections: dict[str, EffectSection], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self.sections = sections
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        bar = self.scope_bar = EffectScopeBar(host._make_effect_preset_bar(), self)
        self.presetTargetChanged.connect(host._sync_effect_preset_bar)
        bar.scopeChanged.connect(self._on_scope_changed)
        bar.overview.clicked.connect(lambda: self._change_view(overview=not host.effect_view.overview))
        bar.collapse.clicked.connect(lambda: self._change_view(collapsed=True))
        bar.restore.clicked.connect(lambda: self._change_view(collapsed=False))
        bar.expand.clicked.connect(lambda: self._change_view(height=0 if host.effect_view.height else _LARGE_HEIGHT))
        bar.pin.clicked.connect(lambda checked: self._change_view(pinned=checked))
        root.addWidget(bar)
        # 布局只负责占位，滚动时舞台和导航可在占位之外吸顶。
        self._has_target = True
        self._beside = False
        self._stage_slot = QWidget(self)
        self._nav_slot = QWidget(self)
        root.addWidget(self._stage_slot)
        root.addWidget(self._nav_slot)
        self._seam = QFrame(self)
        themed(self._seam, lambda: f"background: {palette().shell_bg};")
        self.stage: EffectStage | None = None
        self.track = EffectTrack(self)
        self.jump = EffectJumpBar(self.track, self)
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
            sections[key].more.button.toggled.connect(self._sync_stage)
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

        self.motion = {
            key: MotionFields(sections[key].groups["样式"], key, host._update_style)
            for key in ("entry", "sing", "exit")
        }
        self.wave = wave_field(sections["sing"].groups["样式"], host._update_style)
        self.shine = WipeShineField(sections["sing"].groups["双道反光"], host._update_style)
        self.image = ImageFields(sections["image"].group("样式"), host._update_style, lambda: host._project_generation)

        self.lines = LineEffectEditor(host, self)
        self.lines.changed.connect(self._refresh_lines)
        self.lines.edited.connect(host.lineEffectsEdited)
        self.scope_bar.followRequested.connect(self.lines.follow_all)

        self.roles: RoleEffectEditor | None = None
        self.preset_target: tuple[str | None, bool] = (None, True)
        host.rolesChanged.connect(self._refresh_roles)
        host.roleOrderChanged.connect(self._refresh_roles)
        host.styleChanged.connect(self._on_style_changed)

        self._track: TimingTrack | None = None
        # 只影响舞台看什么，不写进工程：样句用哪个角色，选中多行时看哪一行。
        self._sample_role = ""
        self._picked_row: int | None = None
        host.roleReferencesRemapped.connect(self._on_role_remapped)

        self._current = ""
        self._follows_scroll = False
        self.track.selected.connect(self.select)
        for tile in self.track.tiles.values():
            tile.clicked.connect(self._reveal_later)
        if SkiaThumbnailService.enabled():
            stage = EffectStage(self)
            stage.enable_resizing(self._resize_preview)
            self._add_stage(stage)
        self.track.set_current("entry")
        self.sync_view()

    # ------------------------------------------------------------------ 编辑范围

    def scope(self) -> str:
        return self.scope_bar.scope()

    def set_scope(self, scope: str) -> None:
        """``all`` 改全部歌词，``role`` 改指定角色，``lines`` 改选中的行。"""
        self.scope_bar.pill.setCurrentItem(scope)

    def set_lines(self, rows: tuple, effects: tuple, track: TimingTrack | None = None) -> None:
        """歌词列表里选中的行，它们现在的逐行设置，以及所在的歌词。"""
        self._track = track
        if self._picked_row not in rows:
            self._picked_row = None
        shown = bool(self.lines.rows)
        self.lines.set_lines(rows, effects)
        self.refresh_lyrics()
        if self.scope() == "lines" and shown != bool(rows):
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
        role = self.scope() == "role"
        if role and self.roles is None:
            self.roles = RoleEffectEditor(self._host, self)
            self.roles.targetChanged.connect(self._refresh_roles)
            self.layout().insertWidget(1, self.roles)
        if self.roles is not None and not role:
            self.roles.hide()
        self.scope_bar.sync_scope()
        self.track.set_role_scope(role)
        self.track.tiles["line_band"].setEnabled(not lines)
        self.jump.sync()
        if self._current not in self.track.active_keys() or (lines and self._current == "line_band"):
            self.track.set_current("entry")
        if not role:
            self._set_preset_target(None, True)
            self._show_track(not lines or bool(self.lines.rows))
        if self.stage is not None:
            self.stage.set_effect(self._current)
        self.refresh()
        self._show_section()

    def _show_track(self, visible: bool) -> None:
        self._has_target = visible
        self.sync_view()

    def _all_sections(self):
        yield from self.sections.values()
        yield from self.lines.sections.values()
        if self.roles is not None:
            yield from self.roles.sections.values()

    def _show_section(self) -> None:
        """只显示正在编辑的那一块。"""
        shown = None
        if self.scope() == "all":
            shown = self.sections.get(self._current)
        elif self._editing_lines():
            shown = self.lines.sections.get(self._current)
        elif self.scope() == "role" and self.roles.name:
            shown = self.roles.sections.get(self._current)
        for section in self._all_sections():
            if section is not shown:
                section.hide()
        if shown is not None:
            if shown.isHidden():
                # 先按现在的宽度排好再显示，切换时不会闪一下旧的高度。
                shown.resize(self.width(), shown.height())
                shown.arrange()
            shown.show()

    def _on_style_changed(self, *_args) -> None:
        if self.scope() == "role":
            self._refresh_roles()
        else:
            self._sync_cell_fields()
            self._place_edges()
            self.track.set_states(self.lines.states() if self._editing_lines() else self._states())
            self.jump.sync()
            self._sync_stage()

    def _set_preset_target(self, role: str | None, can_save: bool) -> None:
        # None 是原有的全局预设，空名字表示当前还没有角色。
        if self.preset_target != (role, can_save):
            self.preset_target = (role, can_save)
            self.presetTargetChanged.emit(role, can_save)

    def _refresh_roles(self, *_args) -> None:
        if self.scope() != "role" or self.roles is None:
            return
        names = [name for name in self._sample_roles() if name in self._host._style.custom_style_schemes]
        states = self._states()
        self.roles.refresh(names, self._current, states[self._current])
        self._set_preset_target(self.roles.name, self.roles.can_save_preset())
        self.roles.setVisible(bool(names))
        self.scope_bar.has_roles = bool(names)
        self.scope_bar.sync_scope()
        self._show_track(bool(names))
        if names:
            self.track.set_states(self.roles.states(states))
        self._show_section()
        self.jump.sync()
        self._sync_stage()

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
        self.jump.sync()
        self.scope_bar.sync(self.lines.follows_all())
        self._sync_stage()

    # ------------------------------------------------------------------ 舞台

    def _add_stage(self, stage: EffectStage) -> None:
        self.stage = stage
        stage.set_source(self.stage_lyric)
        stage.picker.picked.connect(self._on_stage_picked)

    def _change_view(self, **changes) -> None:
        view = replace(self._host.effect_view, **changes)
        if view != self._host.effect_view:
            self._host.set_effect_view(view)
            self._host.effectViewChanged.emit(view)

    def _resize_preview(self, height: int) -> None:
        if height:
            height = max(EffectStage.minimum_height_for(self.width()), min(height, EffectViewPreferences.MAX_HEIGHT))
        self._change_view(height=height)

    def sync_view(self) -> None:
        """只记手动选择。自适应时，窄面板默认用特效名，宽面板直接并排显示演出轨。"""
        view = self._host.effect_view
        available = self.stage is not None and self._has_target
        preview = available and not view.collapsed
        self._beside = preview and not view.height and self.width() >= _SIDE_BY_SIDE_WIDTH
        full = self.stage is None or self._beside or view.overview
        self.scope_bar.sync_view(view, available, self._beside)
        self._stage_slot.setVisible(preview)
        height = self.track.height() if self._beside else EffectStage.preview_height(self.width(), view.height)
        self._stage_slot.setFixedHeight(height)
        self._nav_slot.setVisible(self._has_target and not self._beside)
        self._nav_slot.setFixedHeight(self.track.height() if full else self.jump.height_for(self.width()))
        self._seam.setVisible(self._beside)
        self.track.setVisible(self._has_target and full)
        if self.stage is not None:
            self.stage.setVisible(preview)
        self._place_pinned()

    def _sync_stage(self, *_args) -> None:
        if self.stage is None:
            return
        rows = self.preview_rows()
        if rows:
            self.stage.picker.show_lines([(row, line_text(self._track, row)) for row in rows], self.preview_row())
        elif self._editing_lines() or self.scope() == "role":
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
        role = self.roles.name if self.scope() == "role" else self._sample_role
        style = self._host._style
        # 样句没有分页。展开段首尾设置时模拟正在编辑的页，收起后仍看全局。
        if (self.scope() == "all" and self._current in self._choices
                and self.sections[self._current].more.button.isChecked()):
            style = apply_section_edge_animation(style, self._current == "entry", self._current == "exit")
        return sample_lyric(style, role), height

    def _on_stage_picked(self, choice) -> None:
        if self._editing_lines():
            self._picked_row = choice
        else:
            self._sample_role = choice
        self._sync_stage()

    def _on_role_remapped(self, old: str, new: object) -> None:
        if self.roles is not None and self.roles.name == old:
            self.roles.name = str(new or "")
        if self._sample_role == old:
            self._sample_role = str(new or "")

    def _place_pinned(self, *_args) -> None:
        """吸顶只改变位置，不改变布局的占位。取消吸顶后仍可用特效名切换。"""
        if not self._has_target:
            self.jump.hide()
            return
        area = self._scroll_area()
        room = area.viewport().height() if area is not None else 0
        view_top = -self.mapTo(area.viewport(), QPoint()).y() if area is not None else 0
        width = self.width()
        bar_height = self.jump.height_for(width)
        edge = view_top
        if self.stage is not None and not self._stage_slot.isHidden():
            top, height = self._stage_slot.y(), self._stage_slot.height()
            # 矮窗口优先留出设置区。滚动时逐渐裁掉多余空间，滚回去恢复所选高度。
            limit = room - _SETTINGS_ROOM - (0 if self._beside else bar_height + _PIN_GAP)
            minimum = height if self._beside else EffectStage.minimum_height_for(width)
            if not self._beside and not self._host.effect_view.height:
                limit = min(limit, max(minimum, round(room * .36)))
            if self._host.effect_view.pinned and limit >= minimum and view_top > top:
                height = max(height - (view_top - top), min(height, limit))
                top = min(view_top, self.height() - height)
                edge = top + height
            stage_width = width
            if self._beside:
                gap = self.layout().spacing()
                stage_width = round((width - gap) * .48)
                self._seam.setGeometry(stage_width, top, gap, height)
                self._seam.raise_()
                self.track.setGeometry(stage_width + gap, top, width - stage_width - gap, height)
                self.track.raise_()
            self.stage.setGeometry(0, top, stage_width, height)
            self.stage.raise_()
        if not self._beside and not self.track.isHidden():
            self.track.setGeometry(self._nav_slot.geometry())
        if self.track.isHidden():
            # 精简栏本身就是主导航。取消预览吸顶时，等它滚到顶端才固定。
            top = self._nav_slot.y()
            if room >= bar_height + _SETTINGS_ROOM:
                top = max(top, edge)
        elif (not (self._beside and edge > view_top)
              and self.track.y() + self.track.tiles["image"].y() <= edge + bar_height
              and room >= edge - view_top + bar_height + _SETTINGS_ROOM / 2):
            top = edge
        else:
            self.jump.hide()
            return
        gap = _PIN_GAP if top == edge and edge > view_top else 0
        self.jump.top_button.setVisible(view_top > 0)
        self.jump.pin(top, width, gap)
        self.jump.show()

    def _reveal_later(self) -> None:
        """换特效后设置区长短变了，等排好再滚到它的开头。"""
        # 先停掉回顶动画，避免下一帧覆盖新选中特效的滚动位置。
        if self._scroll_motion is not None:
            self._scroll_motion.stop()
        area = self._scroll_area()
        if area is not None and area.verticalScrollBar().value() > 0:
            QTimer.singleShot(0, self._reveal_section)

    def _reveal_section(self) -> None:
        area = self._scroll_area()
        section = next((section for section in self._all_sections() if not section.isHidden()), None)
        if area is None or section is None:
            return
        self.layout().activate()
        area.widget().layout().activate()
        page_y = section.mapTo(area.widget(), QPoint(0, 0)).y()
        for _ in range(3):  # 滚动后舞台会变矮、特效名会出现，顶端占的高度要重新算
            view_top = -self.mapTo(area.viewport(), QPoint(0, 0)).y()
            pinned = [widget.geometry().bottom() + 1 - view_top
                      for widget in (self.stage, self.jump)
                      if widget is not None and not widget.isHidden() and widget.y() >= view_top]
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
            self._nav_slot.installEventFilter(self)
        self.sync_view()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        # 除了占位的这一格，页面自己的可视区变高变矮也要重新算。
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            self._place_pinned()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.sync_view()

    def current(self) -> str:
        return self._current

    def select(self, key: str) -> None:
        """切换正在编辑的特效。"""
        if key not in self.track.active_keys() or key == self._current:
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
        if self.scope() == "role":
            self._refresh_roles()
            self._place_pinned()
            return
        self._sync_cell_fields()
        counts = self._line_counts()
        self._sync_choice_switches()
        self._place_edges()
        self._place_directions()
        needed = self._inherited_parameters(counts)
        self._place_particles(needed)
        self._sync_sing(needed)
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

    def _sync_cell_fields(self) -> None:
        host = self._host
        style = host._style
        for key, combo in self._choices.items():
            edge = getattr(style, "section_head_anim" if key == "entry" else "section_tail_anim")
            self.motion[key].refresh(style, combo.currentData(), edge if style.section_edge_anim_enabled else None)
        self.motion["sing"].refresh(style, host._karaoke_anim_combo.currentData(),
                                    host._reverse_karaoke_anim_combo.currentData())
        self.wave.refresh(style.wave_pct)
        self.shine.refresh(style.wipe_shine_pct, target=host._project_generation)
        self.image.refresh(style)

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
        style = host._style
        for key, field, combo, duration, value, default in (
            ("entry", host._section_head_field, host._section_head_anim_combo,
             host._section_head_duration, style.section_head_duration_ms, style.entry_lead_ms),
            ("exit", host._section_tail_field, host._section_tail_anim_combo,
             host._section_tail_duration, style.section_tail_duration_ms, style.exit_fade_ms),
        ):
            shown = separate and self._current == key
            field.setVisible(shown)
            combo.variant_field.setVisible(shown and combo.variant_field.has_choices())
            duration.refresh(value, default)
            duration.field.setVisible(shown and combo.currentData() not in _NONE)
            summary = f"{field.label.text()} · {combo.currentText()}"
            if value is not None and combo.currentData() not in _NONE:
                summary += f" · {value} ms"
            self.sections[key].more.set_summary(summary if separate else "")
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

    def _inherited_parameters(self, counts: dict[str, int]) -> set[str]:
        """即使全局没开该动画，也能编辑角色或单行正在使用的全局参数。"""
        needed = {key for key, count in counts.items() if count}
        for scheme in self._host._style.custom_style_schemes.values():
            fx = scheme.role_effects
            if fx is None:
                continue
            if fx.entry in ENTRY_PARTICLE_ANIMS:
                needed.add("entry")
            if fx.exit in EXIT_PARTICLE_ANIMS:
                needed.add("exit")
            if fx.particle not in ("inherit", "none") and fx.particle_settings is None:
                needed.add("sing_fx")
            if fx.sing == "zoom_pulse" and (fx.zoom_pulse_peak_pct is None or fx.zoom_pulse_curve_level is None):
                needed.add("zoom_pulse")
            if fx.sing == "pudding_sing" and (fx.pudding_strength_pct is None or fx.pudding_speed_pct is None):
                needed.add("pudding_sing")
            if fx.karaoke_stroke_flash and (fx.stroke_flash_color is None or fx.stroke_flash_strength_pct is None):
                needed.add("flash")
        return needed

    def _place_particles(self, inherited: set[str]) -> None:
        host = self._host
        separate = host._section_edge_check.isChecked()

        def uses(combo, animations) -> bool:
            return combo.currentData() in animations

        entry = uses(host._entry_anim_combo, ENTRY_PARTICLE_ANIMS) or (
            separate and uses(host._section_head_anim_combo, ENTRY_PARTICLE_ANIMS))
        exit_ = uses(host._exit_anim_combo, EXIT_PARTICLE_ANIMS) or (
            separate and uses(host._section_tail_anim_combo, EXIT_PARTICLE_ANIMS))
        needed = {
            "entry": entry or "entry" in inherited,
            "exit": exit_ or "exit" in inherited,
            "sing": host._fx_sing_combo.currentData() not in _NONE or "sing_fx" in inherited,
            "scanline": host._scanline_effect_combo.currentData() not in _NONE,
        }
        if self._current not in needed:
            return
        slot = host._particle_slots[self._current]
        self._move(host._particle_group, slot)
        host._particle_group.setVisible(needed[self._current])
        host._particle_shared_note.setVisible(PARTICLE_TARGETS[self._current] == "anim")
        host._sync_fx_life_fields()

    def _sync_sing(self, inherited: set[str]) -> None:
        host = self._host
        modes = inherited | {host._karaoke_anim_combo.currentData(), host._reverse_karaoke_anim_combo.currentData()}
        host._zoom_group.setVisible("zoom_pulse" in modes)
        host._pudding_group.setVisible("pudding_sing" in modes)
        for field in host._stroke_flash_fields:
            field.setVisible(host._stroke_flash_check.isChecked() or "flash" in inherited)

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
        if host._style.wave_pct:
            sing.append(f"{t('走字波幅')} {host._style.wave_pct}%")
        if host._style.wipe_shine_pct:
            sing.append(f"{t('双道反光')} {host._style.wipe_shine_pct}%")
        if len(sing) > 1 and host._karaoke_anim_combo.currentData() in _NONE:
            sing.pop(0)  # 有别的内容时不必再写「无」
        scanline = host._scanline_shape_combo.currentText()
        if host._scanline_effect_combo.currentData() not in _NONE:
            scanline += " · " + host._scanline_effect_combo.currentText()
        return {
            "post_filter": self._post_filter_state(),
            "image": EffectState(bool(host._style.image_path), self.image.motion.currentText() if host._style.image_path else ""),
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
