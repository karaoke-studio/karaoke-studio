"""Effect preset dialogs: save, apply confirmation and the library."""

from __future__ import annotations

from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox as FluentCheckBox,
    ComboBox as FluentComboBox,
    EditableComboBox as FluentEditableComboBox,
    InfoBar,
    LineEdit as FluentLineEdit,
    ListWidget as FluentListWidget,
    PrimaryPushButton as FluentPrimaryPushButton,
    PushButton as FluentPushButton,
    SubtitleLabel,
)

from krok_helper.qfluent_compat import dialog_actions, dialog_layout
from krok_helper.subtitle_render.domain.band_presets import band_preset, preset_id_for_image
from krok_helper.subtitle_render.domain.effect_catalog import ROLE_SING_OPTIONS, effect_label
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.role_effects import WIPE_FIELDS, RoleEffects
from krok_helper.subtitle_render.domain.timing import post_filters_from_payload
from krok_helper.subtitle_render.frontend.properties.pages.post_filter_stack import post_filter_stack_label
from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import (
    fluent_button_row,
    fluent_get_editable_choice,
    fluent_get_text,
    fluent_question,
)
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.settings.effect_presets import (
    EFFECT_PRESET_BLOCKS,
    EffectPreset,
    block_enabled,
    capture_effect_blocks,
    delete_effect_preset_rows,
    find_effect_preset,
    reorder_effect_preset_rows,
    role_block_off,
    role_effect_blocks,
    style_block_enabled,
    upsert_effect_preset_rows,
)
from .preset_manager import _PresetDropIndicatorStyle
from .text import PropertyDialog, add_choice, bind, caption, t

EFFECT_BLOCK_TITLES: dict[str, str] = {
    "animation": "入场、退场与唱字",
    "scanline": "扫字线",
    "particles": "粒子参数",
    "post_filter": "画面后期",
    "line_band": "行背景带",
    "volume": "音量柱",
    "lit": "指示灯",
}
"""预设按块保存：入场、退场、唱字动画、唱字粒子的种类与唱字闪光同属第一块。"""

EFFECT_BLOCK_CHIPS: dict[str, str] = {
    "animation": "动画",
    "scanline": "扫字线",
    "particles": "粒子",
    "post_filter": "后期",
    "line_band": "背景带",
    "volume": "音量柱",
    "lit": "指示灯",
}
"""预设库行内的短标签。"""

_ROLE_BLOCK_TITLES = {
    "entry": "入场动画",
    "sing": "唱字动画",
    "exit": "退场动画",
    "wipe": "走字",
    "flash": "唱字闪光",
    "particle": "唱字粒子",
    "image": "图片装饰",
}
_ROLE_SING_LABELS = {key: label for label, key in ROLE_SING_OPTIONS}

_KARAOKE_LABELS = {
    "none": "Wipe",
    "no_wipe": "无 Wipe",
    "utopia": "Utopia",
    "zoom_pulse": "整字放大",
    "pudding_sing": "布丁弹字",
}
_SCANLINE_SHAPE_LABELS = {
    "band": "普通高亮",
    "energy_pulse": "能量脉冲",
    "flame": "烈焰棒",
    "bubble": "水泡",
    "guiding_star": "引路星",
    "image": "自定义图片",
}
_LIT_STYLE_LABELS = {
    "volume": "音量柱",
    "circle": "圆形",
    "square": "方形",
    "rounded": "圆角",
    "star": "星型",
    "note8": "八分音符",
    "note16": "十六分音符",
    "notepair": "组合八分音符",
    "image": "图片",
}
_STYLE_DEFAULTS = {item.name: getattr(Style(), item.name) for item in dataclass_fields(Style)}


def _value(values: Mapping[str, object], name: str) -> Any:
    return values.get(name, _STYLE_DEFAULTS.get(name))


def effect_block_summary(block: str, values: Mapping[str, object]) -> str:
    """One-line description of a block's saved values (current UI language)."""
    if block == "animation":
        karaoke = str(_value(values, "karaoke_anim") or "none")
        return t(
            "入场 {entry} · 退场 {exit} · 唱字 {karaoke}",
            entry=t(effect_label("entry", str(_value(values, "entry_anim")))),
            exit=t(effect_label("exit", str(_value(values, "exit_anim")))),
            karaoke=t(_KARAOKE_LABELS.get(karaoke, karaoke)),
        )
    if block == "particles":
        return t(
            "唱字粒子 {count} 个 · 扫字线粒子 {scanline_count} 个",
            count=_value(values, "fx_particle_count"),
            scanline_count=_value(values, "scanline_effect_count"),
        )
    if not block_enabled(block, values):
        return t("关")
    if block == "scanline":
        shape = str(_value(values, "scanline_shape") or "band")
        text = t(_SCANLINE_SHAPE_LABELS.get(shape, shape))
        effect = str(_value(values, "scanline_effect") or "none")
        if effect != "none":
            text += " · " + t(effect_label("scanline_effect", effect))
        return text
    if block == "post_filter":
        label = post_filter_stack_label(post_filters_from_payload(values.get("post_filters")))
        return label or t("关")
    if block == "line_band":
        image = str(_value(values, "line_band_image") or "")
        preset = band_preset(preset_id_for_image(image) or "")
        if preset is not None:
            return t(preset.label)
        return Path(image).name if image else t("未选择图片")
    if block == "volume":
        return t("{count} 根柱", count=_value(values, "volume_column_count"))
    if block == "lit":
        style = str(_value(values, "lit_style") or "circle")
        return t(
            "{count} 个 · {shape}",
            count=_value(values, "lit_number"),
            shape=t(_LIT_STYLE_LABELS.get(style, style)),
        )
    return ""


def _role_block_summary(block: str, fx: RoleEffects) -> str:
    if role_block_off(fx, block):
        return t("关")
    if block in ("entry", "exit"):
        action = getattr(fx, block)
        duration = getattr(fx, f"{block}_duration_ms")
        label = t(effect_label(block, action))
        return label if duration is None else f"{label} · {duration} ms"
    if block == "sing":
        return t(_ROLE_SING_LABELS.get(fx.sing, fx.sing))
    if block == "wipe":
        options = (
            ("走字波幅", fx.wave_pct, "%"), ("双道反光", fx.wipe_shine_pct, "%"),
            ("走字边界羽化", fx.wipe_feather_px, " px"),
        )
        return " · ".join(f"{t(title)} {value}{unit}" for title, value, unit in options if value is not None)
    if block == "flash":
        return t("开")
    if block == "particle":
        return t("、").join(t(effect_label("sing_fx", key)) for key in (fx.particle, *fx.sing_fx_extra))
    if block == "image":
        return Path(fx.image_path or "").name
    return ""

def role_effect_summary(values: dict) -> str:
    parts = []
    for key, title in (("entry", "入场动画"), ("sing", "唱字动画"), ("exit", "退场动画")):
        value = values.get(key)
        if not isinstance(value, str):
            continue
        if value == "none":
            parts.append(t("{effect}：{value}", effect=t(title), value=t("关")))
        elif key == "sing":
            parts.append(t(_ROLE_SING_LABELS.get(value, value)))
        else:
            parts.append(t(effect_label(key, value)))
    if any(key in values for key in (*WIPE_FIELDS, "wipe_feather_px")):
        parts.append(t("走字"))
    for key, title in (("karaoke_stroke_flash", "唱字闪光"), ("particle", "唱字粒子"), ("image_path", "图片装饰")):
        if key in values:
            enabled = values[key] not in (False, "none", "")
            parts.append(t(title) if enabled else t("{effect}：{value}", effect=t(title), value=t("关")))
    return " · ".join(parts)


def effect_preset_chips(preset: EffectPreset) -> str:
    return " · ".join(t(EFFECT_BLOCK_CHIPS[block]) for block in preset.known_blocks())


def _join_names(names: list[str], limit: int = 5) -> str:
    text = t("、").join(names[:limit])
    if len(names) > limit:
        text += t(" 等 {count} 个", count=len(names))
    return text


class _BlockChecklist(QFrame):
    """A checkbox per block with its one-line summary underneath."""

    def __init__(
        self,
        blocks: Iterable[str],
        summaries: Callable[[str], str],
        checked: Callable[[str], bool],
        notes: Callable[[str], str] = lambda _block: "",
        titles: Mapping[str, str] = EFFECT_BLOCK_TITLES,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("EffectPresetBlockList")
        self._summaries = summaries
        self._notes = notes
        self.checks: dict[str, FluentCheckBox] = {}
        self._summary_labels: dict[str, QLabel] = {}
        self._note_labels: dict[str, QLabel] = {}
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 8, 12, 8)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        for row, block in enumerate(blocks):
            check = FluentCheckBox(self)
            bind(check.setText, titles[block])
            check.setChecked(bool(checked(block)))
            summary = CaptionLabel(self)
            summary.setTextFormat(Qt.TextFormat.PlainText)
            summary.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
            note = CaptionLabel(self)
            themed(note, lambda: f"color: {'#F5C46B' if getattr(palette(), 'is_dark', False) else '#8A5300'};")
            grid.addWidget(check, row, 0)
            if block in _ROLE_BLOCK_TITLES:
                check.toggled.connect(note.setVisible)
            details = QHBoxLayout()
            details.addWidget(summary, 1)
            details.addWidget(note)
            grid.addLayout(details, row, 1)
            self.checks[block] = check
            self._summary_labels[block] = summary
            self._note_labels[block] = note
        themed(
            self,
            lambda: (
                "QFrame#EffectPresetBlockList { "
                f"background: {palette().secondary_button_bg}; "
                f"border: 1px solid {palette().card_border}; "
                "border-radius: 7px; }"
            ),
        )
        self.retranslate()

    def retranslate(self) -> None:
        for block, label in self._summary_labels.items():
            check = self.checks[block]
            check.setMinimumWidth(check.sizeHint().width())
            text = self._summaries(block)
            if block in ("image", "particle", "wipe"):
                mode = Qt.TextElideMode.ElideMiddle if block == "image" else Qt.TextElideMode.ElideRight
                short = label.fontMetrics().elidedText(text, mode, 300)
                label.setToolTip(text if short != text else "")
                text = short
            label.setText(text)
            if block in _ROLE_BLOCK_TITLES:
                label.setMinimumWidth(label.sizeHint().width())
            self._note_labels[block].setText(self._notes(block))

    def selected(self) -> list[str]:
        return [block for block, check in self.checks.items() if check.isChecked()]


class SaveEffectPresetDialog(PropertyDialog):
    """Name, group and blocks for a new (or overwritten) effect preset."""

    def __init__(
        self,
        style: Style,
        presets: list[EffectPreset],
        *,
        default_group: str = "",
        role_name: str | None = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent.window() if parent is not None else None)
        bind(self.setWindowTitle, "保存角色特效预设" if role_name else "保存特效预设")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumWidth(520)
        self._style = style
        self._presets = list(presets)
        layout = dialog_layout(self)
        hint = CaptionLabel(self)
        hint.setTextFormat(Qt.TextFormat.PlainText)
        if role_name:
            bind(hint.setText, "勾选角色“{name}”要保存的特效。应用预设时只修改勾选的项目。", name=role_name)
        else:
            bind(hint.setText, "勾选要保存的特效分块；应用预设时只会改动这些分块。")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QGridLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(6)
        form.addWidget(caption(BodyLabel("预设名称", self)), 0, 0)
        self.name_edit = FluentLineEdit(self)
        bind(self.name_edit.setPlaceholderText, "例如：夏日扫光")
        if role_name:
            self.name_edit.setText(role_name)
            self.name_edit.selectAll()
        form.addWidget(self.name_edit, 0, 1)
        form.addWidget(caption(BodyLabel("分组", self)), 1, 0)
        self.group_combo = FluentEditableComboBox(self)
        self.group_combo.setClearButtonEnabled(True)
        bind(self.group_combo.setPlaceholderText, "留空则归入未分组")
        for group in sorted({preset.group for preset in self._presets if preset.group}):
            self.group_combo.addItem(group)
        self.group_combo.setText(default_group)
        form.addWidget(self.group_combo, 1, 1)
        form.setColumnStretch(1, 1)
        layout.addLayout(form)

        self._overwrite_label = CaptionLabel(self)
        self._overwrite_label.setWordWrap(True)
        themed(
            self._overwrite_label,
            lambda: f"color: {'#F5C46B' if getattr(palette(), 'is_dark', False) else '#8A5300'};",
        )
        layout.addWidget(self._overwrite_label)

        if role_name:
            fx = style.custom_style_schemes[role_name].role_effects or RoleEffects()
            groups = role_effect_blocks(fx)
            self._checklist = _BlockChecklist(
                [block for block in _ROLE_BLOCK_TITLES if block in groups],
                titles=_ROLE_BLOCK_TITLES,
                summaries=lambda block: _role_block_summary(block, fx),
                checked=lambda _block: True,
                notes=lambda block: t("应用时会关闭") if role_block_off(fx, block) else "",
                parent=self,
            )
        else:
            values = capture_effect_blocks(style, EFFECT_PRESET_BLOCKS)
            self._checklist = _BlockChecklist(
                EFFECT_PRESET_BLOCKS,
                summaries=lambda block: effect_block_summary(block, values[block]),
                checked=lambda block: style_block_enabled(style, block),
                notes=lambda block: (
                    t("应用时会关闭") if not block_enabled(block, values[block]) else ""
                ),
                parent=self,
            )
        layout.addWidget(self._checklist)

        button_row, self.ok_button, _cancel = fluent_button_row(
            self, ok_text=t("保存"), cancel_text=t("取消")
        )
        layout.addLayout(button_row)
        self.name_edit.textChanged.connect(self._refresh)
        self.group_combo.currentTextChanged.connect(self._refresh)
        for check in self._checklist.checks.values():
            check.stateChanged.connect(self._refresh)
        self._refresh()
        self.name_edit.setFocus()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "_checklist"):
            self._checklist.retranslate()
            self._refresh()

    def name(self) -> str:
        return self.name_edit.text().strip()

    def group(self) -> str:
        return self.group_combo.text().strip()

    def selected_blocks(self) -> list[str]:
        return self._checklist.selected()

    def overwrite_target(self) -> Optional[EffectPreset]:
        return find_effect_preset(self._presets, self.name(), self.group()) if self.name() else None

    def _refresh(self, *_args: Any) -> None:
        target = self.overwrite_target()
        self._overwrite_label.setVisible(target is not None)
        if target is not None:
            self._overwrite_label.setText(
                t(
                    "分组“{group}”中已有同名预设，保存后会覆盖它。",
                    group=target.group or t("未分组"),
                )
            )
        self.ok_button.setEnabled(bool(self.name()) and bool(self.selected_blocks()))


class ApplyEffectPresetDialog(PropertyDialog):
    """Choose blocks to apply and review what will not carry over."""

    def __init__(
        self,
        preset: EffectPreset,
        *,
        missing_roles: Callable[[list[str]], list[str]],
        missing_images: Callable[[list[str]], list[str]],
        override_counts: Optional[Mapping[str, int]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent.window() if parent is not None else None)
        bind(self.setWindowTitle, "应用特效预设")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumWidth(520)
        self._preset = preset
        self._missing_roles = missing_roles
        self._missing_images = missing_images
        self._override_counts = dict(override_counts or {})
        layout = dialog_layout(self)
        heading = BodyLabel(self)
        bind(heading.setText, "将“{name}”应用到当前工程：", name=preset.name)
        layout.addWidget(heading)
        blocks = preset.known_blocks()
        self._checklist = _BlockChecklist(
            blocks,
            summaries=lambda block: effect_block_summary(block, preset.blocks[block]),
            checked=lambda _block: True,
            parent=self,
        )
        layout.addWidget(self._checklist)
        self._notes = CaptionLabel(self)
        self._notes.setWordWrap(True)
        layout.addWidget(self._notes)
        undo_hint = caption(CaptionLabel("未勾选的分块保持不变；应用后可一步撤销。", self))
        undo_hint.setWordWrap(True)
        layout.addWidget(undo_hint)
        button_row, self.ok_button, _cancel = fluent_button_row(
            self, ok_text=t("应用"), cancel_text=t("取消")
        )
        layout.addLayout(button_row)
        for check in self._checklist.checks.values():
            check.stateChanged.connect(self._refresh)
        self._refresh()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "_checklist"):
            self._checklist.retranslate()
            self._refresh()

    def selected_blocks(self) -> list[str]:
        return self._checklist.selected()

    def notes(self) -> list[str]:
        blocks = self.selected_blocks()
        lines: list[str] = []
        roles = self._missing_roles(blocks)
        if roles:
            lines.append(t("项目中没有角色 {names}，将改用全局默认配色。", names=_join_names(roles)))
        images = self._missing_images(blocks)
        if images:
            lines.append(
                t("找不到图片 {names}，应用后需要重新选择。", names=_join_names([Path(p).name for p in images]))
            )
        override_texts = {
            "animation": "有 {count} 行设置了逐行动画，保持不变。",
            "post_filter": "有 {count} 行设置了逐行后期，保持不变。",
            "volume": "有 {count} 行单独设置了音量柱，保持不变。",
            "lit": "有 {count} 行单独设置了指示灯，保持不变。",
        }
        for block in blocks:
            count = int(self._override_counts.get(block, 0) or 0)
            if count and block in override_texts:
                lines.append(t(override_texts[block], count=count))
        return lines

    def _refresh(self, *_args: Any) -> None:
        lines = self.notes()
        self._notes.setText("\n".join(f"• {line}" for line in lines))
        self._notes.setVisible(bool(lines))
        self.ok_button.setEnabled(bool(self.selected_blocks()))


class _EffectPresetList(FluentListWidget):
    """Drag-reorderable preset list with the library's insertion marker."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._drop_indicator_style = _PresetDropIndicatorStyle()
        self._drop_indicator_style.setParent(self)
        self.setStyle(self._drop_indicator_style)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)


_NO_GROUP = "\x00ungrouped"


class EffectPresetLibraryDialog(PropertyDialog):
    """Browse, organize and apply effect presets.

    ``library`` 提供 ``load()`` / ``update(op)``：每次改动都在最新的磁盘
    行上执行一次操作，多实例同时打开时互不覆盖。``apply_preset`` 由属性
    面板提供，返回是否真的应用；``save_current`` 打开保存对话框并返回新
    预设 id。
    """

    def __init__(
        self,
        library: Any,
        *,
        apply_preset: Callable[[EffectPreset], bool],
        save_current: Callable[[QWidget], Optional[str]],
        role_name: str | None = None,
        can_save: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._role_library = role_name is not None
        title_text = "角色特效预设库" if self._role_library else "特效预设库"
        bind(self.setWindowTitle, title_text)
        self.resize(600, 480)
        self._library = library
        self._apply_preset = apply_preset
        self._save_current = save_current
        self._presets: list[EffectPreset] = []
        layout = dialog_layout(self)
        title = caption(SubtitleLabel(title_text, self))
        themed(
            title,
            lambda: f"color: {palette().title_text}; font-size: 15pt; font-weight: 600;",
        )
        layout.addWidget(title)
        if self._role_library:
            self._target_label = CaptionLabel(self)
            self._target_label.setWordWrap(True)
            self._target_label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self._target_label)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(8)
        filter_row.addWidget(caption(BodyLabel("过滤:", self)))
        self._filter_edit = FluentLineEdit(self)
        bind(self._filter_edit.setPlaceholderText, "输入名称搜索...")
        self._filter_edit.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self._filter_edit, 1)
        filter_row.addWidget(caption(BodyLabel("分组:", self)))
        self._group_filter = FluentComboBox(self)
        self._group_filter.setMinimumWidth(120)
        self._group_filter.currentIndexChanged.connect(self._apply_filter)
        filter_row.addWidget(self._group_filter)
        layout.addLayout(filter_row)

        self._list = _EffectPresetList(self)
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._list.setIconSize(QSize(0, 0))
        self._list.itemSelectionChanged.connect(self._sync_buttons)
        self._list.itemDoubleClicked.connect(lambda _item: self._on_apply())
        self._list.model().rowsMoved.connect(self._on_rows_moved)
        layout.addWidget(self._list, 1)
        layout.addWidget(caption(CaptionLabel("拖动排序 · 双击应用", self)))
        self._empty_label = caption(BodyLabel(
            "暂无匹配的角色特效预设。" if self._role_library else "暂无特效预设。可以把当前工程的特效保存为预设。", self
        ))
        self._empty_label.setWordWrap(True)
        layout.addWidget(self._empty_label)

        edit_row = QHBoxLayout()
        edit_row.setContentsMargins(0, 0, 0, 0)
        edit_row.setSpacing(8)
        self._save_btn = caption(FluentPushButton("保存当前特效…", self))
        self._save_btn.clicked.connect(self._on_save_current)
        self._rename_btn = caption(FluentPushButton("重命名", self))
        self._rename_btn.clicked.connect(self._on_rename)
        self._group_btn = caption(FluentPushButton("设置分组", self))
        self._group_btn.clicked.connect(self._on_set_group)
        self._delete_btn = caption(FluentPushButton("删除", self))
        self._delete_btn.clicked.connect(self._on_delete)
        for button in (self._save_btn, self._rename_btn, self._group_btn, self._delete_btn):
            edit_row.addWidget(button)
        edit_row.addStretch(1)
        layout.addLayout(edit_row)

        self._apply_btn = caption(FluentPrimaryPushButton(
            "应用到当前角色" if self._role_library else "应用到当前工程", self
        ))
        self._apply_btn.clicked.connect(self._on_apply)
        close_btn = caption(FluentPushButton("关闭", self))
        close_btn.clicked.connect(self.accept)
        layout.addLayout(dialog_actions(self._apply_btn, close_btn))
        self.set_target(role_name, can_save)
        self.reload()

    def set_target(self, role_name: str | None, can_save: bool) -> None:
        # 预设库是非模态窗口，换角色时同步应用目标，跨库时关闭旧窗口。
        if (role_name is not None) != self._role_library or role_name == "":
            self.reject()
            return
        if self._role_library:
            bind(self._target_label.setText, "将预设应用到角色“{name}”时，其他特效保持不变。可一步撤销。", name=role_name)
            self._save_btn.setEnabled(can_save)

    # -- data ---------------------------------------------------------------

    def presets(self) -> list[EffectPreset]:
        return list(self._presets)

    def reload(self, selected: Iterable[str] = ()) -> None:
        self._presets = list(self._library.load())
        self._populate(selected)

    def _commit(self, op: Callable[[object], list[dict]], selected: Iterable[str] = ()) -> None:
        self._presets = list(self._library.update(op))
        self._populate(selected)

    def _by_id(self, preset_id: str) -> Optional[EffectPreset]:
        return next((preset for preset in self._presets if preset.preset_id == preset_id), None)

    def selected_ids(self) -> list[str]:
        return [
            str(item.data(Qt.ItemDataRole.UserRole))
            for item in self._list.selectedItems()
            if not item.isHidden()
        ]

    # -- view ---------------------------------------------------------------

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "_list"):
            self._populate(self.selected_ids())

    def _populate(self, selected: Iterable[str] = ()) -> None:
        wanted = set(selected) or set(self.selected_ids())
        self._refresh_group_filter()
        self._list.blockSignals(True)
        self._list.clear()
        for preset in self._presets:
            item = QListWidgetItem()
            group = f" [{preset.group}]" if preset.group else ""
            if self._role_library:
                chips = role_effect_summary(preset.blocks.get("role", {}))
                details = [chips]
            else:
                chips = effect_preset_chips(preset)
                details = [
                    f"{t(EFFECT_BLOCK_TITLES[block])}：{effect_block_summary(block, preset.blocks[block])}"
                    for block in preset.known_blocks()
                ]
            item.setText(f"{preset.name}{group}    {chips}")
            item.setToolTip("\n".join([preset.name, *details]))
            item.setData(Qt.ItemDataRole.UserRole, preset.preset_id)
            item.setData(Qt.ItemDataRole.UserRole + 1, preset.group)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
            self._list.addItem(item)
            if preset.preset_id in wanted:
                item.setSelected(True)
                self._list.setCurrentItem(item)
        self._list.blockSignals(False)
        if not self._list.selectedItems() and self._list.count():
            self._list.setCurrentRow(0)
            self._list.item(0).setSelected(True)
        self._apply_filter()

    def _refresh_group_filter(self) -> None:
        current = self._group_filter.currentData()
        blocked = self._group_filter.blockSignals(True)
        self._group_filter.clear()
        add_choice(self._group_filter, "全部分组", userData=None)
        if any(not preset.group for preset in self._presets):
            add_choice(self._group_filter, "（未分组）", userData=_NO_GROUP)
        for group in sorted({preset.group for preset in self._presets if preset.group}):
            self._group_filter.addItem(group, userData=group)
        index = self._group_filter.findData(current)
        self._group_filter.setCurrentIndex(index if index >= 0 else 0)
        self._group_filter.blockSignals(blocked)

    def _apply_filter(self, *_args: Any) -> None:
        needle = self._filter_edit.text().strip().lower()
        group_filter = self._group_filter.currentData()
        visible = 0
        for row in range(self._list.count()):
            item = self._list.item(row)
            preset = self._by_id(str(item.data(Qt.ItemDataRole.UserRole)))
            name = preset.name.lower() if preset is not None else ""
            group = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
            if group_filter == _NO_GROUP:
                group_ok = not group
            else:
                group_ok = group_filter is None or group == str(group_filter)
            shown = (not needle or needle in name) and group_ok
            item.setHidden(not shown)
            if not shown:
                item.setSelected(False)
            visible += int(shown)
        self._empty_label.setVisible(visible == 0)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        count = len(self.selected_ids())
        self._apply_btn.setEnabled(count == 1)
        self._rename_btn.setEnabled(count == 1)
        self._group_btn.setEnabled(count > 0)
        self._delete_btn.setEnabled(count > 0)

    # -- actions ------------------------------------------------------------

    def _on_rows_moved(self, *_args: Any) -> None:
        order = [
            str(self._list.item(row).data(Qt.ItemDataRole.UserRole))
            for row in range(self._list.count())
        ]
        if order == [preset.preset_id for preset in self._presets]:
            return
        self._commit(lambda rows: reorder_effect_preset_rows(rows, order), self.selected_ids())

    def _on_apply(self) -> None:
        ids = self.selected_ids()
        if len(ids) != 1:
            return
        preset = self._by_id(ids[0])
        if preset is not None:
            self._apply_preset(preset)

    def _on_save_current(self) -> None:
        preset_id = self._save_current(self)
        if preset_id:
            self._filter_edit.clear()
            self.reload([preset_id])

    def _name_taken(self, name: str, group: str, ignore: set[str]) -> bool:
        return any(
            preset.name == name and preset.group == group and preset.preset_id not in ignore
            for preset in self._presets
        )

    def _on_rename(self) -> None:
        ids = self.selected_ids()
        preset = self._by_id(ids[0]) if len(ids) == 1 else None
        if preset is None:
            return
        new, ok = fluent_get_text(
            self,
            t("重命名特效预设"),
            t("预设名称"),
            text=preset.name,
            placeholder=t("输入预设名称"),
        )
        new = new.strip() if ok else ""
        if not new or new == preset.name:
            return
        if self._name_taken(new, preset.group, {preset.preset_id}):
            InfoBar.warning(
                title=t("名称已存在"),
                content=t(
                    "分组“{group}”中已经存在特效预设“{new}”。",
                    group=preset.group or t("未分组"),
                    new=new,
                ),
                parent=self,
                duration=2000,
            )
            return
        renamed = EffectPreset(
            name=new, group=preset.group, blocks=preset.blocks,
            preset_id=preset.preset_id, extra=preset.extra,
        )
        self._commit(lambda rows: upsert_effect_preset_rows(rows, renamed), [preset.preset_id])

    def _on_set_group(self) -> None:
        ids = self.selected_ids()
        presets = [preset for preset in (self._by_id(i) for i in ids) if preset is not None]
        if not presets:
            return
        groups = [""] + sorted({preset.group for preset in self._presets if preset.group})
        group, ok = fluent_get_editable_choice(
            self,
            t("设置分组"),
            t("分组（留空则移到未分组）"),
            groups,
            text=presets[0].group if len(presets) == 1 else "",
            placeholder=t("留空则移到未分组"),
        )
        if not ok:
            return
        group = str(group).strip()
        moving = {preset.preset_id for preset in presets}
        names = [preset.name for preset in presets]
        conflicts = sorted(
            {name for name in names if names.count(name) > 1}
            | {preset.name for preset in presets if self._name_taken(preset.name, group, moving)}
        )
        if conflicts:
            InfoBar.warning(
                title=t("分组中存在同名预设"),
                content=t("、").join(conflicts),
                parent=self,
                duration=2500,
            )
            return

        def op(rows: object) -> list[dict]:
            for preset in presets:
                moved = EffectPreset(
                    name=preset.name, group=group, blocks=preset.blocks,
                    preset_id=preset.preset_id, extra=preset.extra,
                )
                rows = upsert_effect_preset_rows(rows, moved)
            return rows  # type: ignore[return-value]

        self._commit(op, ids)

    def _on_delete(self) -> None:
        ids = self.selected_ids()
        names = [preset.name for preset in (self._by_id(i) for i in ids) if preset is not None]
        if not names:
            return
        if not fluent_question(
            self,
            t("删除特效预设"),
            t(
                "确定要从特效预设库删除“{names}”吗？\n当前工程的特效不会受到影响。",
                names=_join_names(names),
            ),
            yes_text=t("删除"),
            no_text=t("取消"),
            default_cancel=True,
        ):
            return
        self._commit(lambda rows: delete_effect_preset_rows(rows, ids))
