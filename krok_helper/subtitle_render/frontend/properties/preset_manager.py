"""Style-preset library dialogs and N3 template import workflow."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from PyQt6.QtCore import QEvent, QPoint, QRectF, QSize, QTimer, Qt, pyqtSignal as Signal
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QIcon,
    QPainter,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QProxyStyle,
    QStyle,
    QVBoxLayout,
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
    RadioButton as FluentRadioButton,
    ScrollArea as FluentScrollArea,
    SubtitleLabel,
    ToolTip,
)

from krok_helper.qfluent_compat import dialog_actions, dialog_layout
from krok_helper.localization import localized_processing_message
from krok_helper.subtitle_render.domain.models import (
    PRESET_REFERENCE_HEIGHT,
    TITLE_SCHEME_NAME,
    StylePreset,
    Style,
    SubtitleStyleScheme,
    rescale_scheme_font_sizes,
)
from krok_helper.subtitle_render.settings.property_controllers import copy_preset_appearance
from krok_helper.subtitle_render.frontend.dialogs.fluent_dialogs import (
    fluent_button_row,
    fluent_choice,
    fluent_get_editable_choice,
    fluent_get_text,
    fluent_question,
    fluent_warning,
)
from krok_helper.subtitle_render.frontend.properties.controls.font_preview import _FontPreviewWidget
from krok_helper.subtitle_render.frontend.widgets.theme import palette, themed
from krok_helper.subtitle_render.frontend.widgets.role_colors import (
    paint_fill_swatch,
    scheme_color_tooltip,
    scheme_text_fills,
    swatch_icon_from_pixmap,
)
from krok_helper.subtitle_render.n3.template_import import (
    N3_TEMPLATE_FILTER,
    N3_TEMPLATE_SOURCE_TYPE,
    default_n3_template_directories,
    find_n3_template_files,
    load_n3_font_templates,
    merge_n3_template_presets,
    resolve_n3_template_preset,
)
from .text import PropertyDialog, add_choice, bind, caption, t


_PRESET_NO_GROUP = "\x00ungrouped"


class _PresetStylePreviewTip(ToolTip):
    """One reusable asynchronous glyph preview, owned by the library dialog."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent=parent)
        # A native tooltip must never become the active tool window; activating
        # it would deactivate the library and immediately dismiss the preview.
        self.setWindowFlags(Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setDuration(0)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.label.hide()
        self.preview = _FontPreviewWidget(self.container)
        self.preview.target_caption.setFixedWidth(self.preview.canvas.width())
        self.preview.target_caption.setTextFormat(Qt.TextFormat.PlainText)
        self.containerLayout.addWidget(self.preview)

    def set_preset(self, name: str, style: Style) -> None:
        self.preview.canvas.cancel_sample()
        self.preview.set_preview_state(style, "custom:__preset_preview__", "japanese")
        caption = self.preview.target_caption
        caption.setText(caption.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, caption.width()))
        caption.setAccessibleName(name)
        self.setAccessibleName(t("样式预设预览：{name}", name=name))
        self.container.adjustSize()
        self.adjustSize()

    def position_at(self, view: QWidget, row_rect) -> None:
        anchor = view.mapToGlobal(row_rect.topRight())
        screen = QApplication.screenAt(anchor) or view.screen()
        available = screen.availableGeometry()
        x = anchor.x() + 8
        if x + self.width() > available.right():
            x = view.mapToGlobal(row_rect.topLeft()).x() - self.width() - 8
        y = anchor.y() - 8
        x = max(available.left(), min(x, available.right() - self.width() + 1))
        y = max(available.top(), min(y, available.bottom() - self.height() + 1))
        self.move(x, y)


class _PresetDropIndicatorStyle(QProxyStyle):
    """Restyle Qt's own insertion marker without changing drop geometry."""

    def drawPrimitive(self, element, option, painter, widget=None) -> None:  # noqa: N802
        if element != QStyle.PrimitiveElement.PE_IndicatorItemViewItemDrop:
            super().drawPrimitive(element, option, painter, widget)
            return
        rect = QRectF(option.rect)
        left, right = rect.left() + 12, rect.right() - 12
        if right <= left:
            return
        # Native edge markers can have zero height; keep the rounded cap visible
        # when inserting at the very top/bottom of the viewport.
        bounds = painter.viewport()
        y = max(bounds.top() + 4.0, min(rect.center().y(), bounds.bottom() - 4.0))
        accent = QColor(palette().accent_primary)
        halo = QColor(accent)
        halo.setAlpha(32)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawRoundedRect(QRectF(left, y - 4, right - left, 8), 4, 4)
        painter.setBrush(accent)
        painter.drawRoundedRect(QRectF(left + 3, y - 1, right - left - 3, 2), 1, 1)
        painter.drawEllipse(QRectF(left, y - 3, 6, 6))
        painter.restore()


class _ReorderablePresetList(FluentListWidget):
    """Keep a completed/cancelled drag from acting as a checkbox click."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # Give the proxy its own base style. Passing self.style() would transfer
        # ownership of the application/shared style to this short-lived list.
        self._drop_indicator_style = _PresetDropIndicatorStyle()
        self._drop_indicator_style.setParent(self)
        self.setStyle(self._drop_indicator_style)
        self.drag_started = False
        self._checkbox_pressed = False
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.drag_started = False
        item = self.itemAt(event.pos())
        rect = self.visualItemRect(item) if item is not None else None
        self._checkbox_pressed = rect is not None and rect.left() + 11 <= event.pos().x() <= rect.left() + 38
        super().mousePressEvent(event)

    def startDrag(self, supported_actions) -> None:  # noqa: N802
        if self._checkbox_pressed:
            return
        self.drag_started = True
        super().startDrag(supported_actions)
        self.updateSelectedRows()


def resolve_preset_for_target(
    preset: StylePreset,
    *,
    target_height: int,
    lyrics_dir: str | Path | None = None,
) -> StylePreset:
    """把预设解析到目标输出高度，供应用到工程时使用。

    N3 模板预设优先按保留的 payload 重新解析（精确）；其余预设按记录的
    ``reference_height`` 等比换算。返回的预设身份字段原样保留，仅 scheme
    换算到目标高度，``reference_height`` 同步改写为 ``target_height``。
    """

    if preset.source_type == N3_TEMPLATE_SOURCE_TYPE:
        resolved, _warnings = resolve_n3_template_preset(
            preset,
            target_height=target_height,
            lyrics_dir=lyrics_dir,
        )
        return resolved
    return StylePreset(
        name=preset.name,
        group=preset.group,
        scheme=rescale_scheme_font_sizes(
            deepcopy(preset.scheme),
            preset.reference_height,
            target_height,
        ),
        preset_id=preset.preset_id,
        source_type=preset.source_type,
        source_data=deepcopy(preset.source_data),
        reference_height=max(1, int(target_height)),
    )


def _normalize_style_presets(
    presets: dict[str, StylePreset | SubtitleStyleScheme],
) -> dict[str, StylePreset]:
    """Normalize preset mappings while preserving stable preset identities.

    Legacy mappings use the preset name as the key.  New mappings use a stable
    ``preset_id`` so equal names can coexist in different groups.
    """
    result: dict[str, StylePreset] = {}
    for raw_id, value in presets.items():
        fallback = str(raw_id).strip()
        if isinstance(value, StylePreset):
            name = str(value.name).strip() or fallback
            if not name:
                continue
            preset_id = str(value.preset_id).strip() or fallback
            if not preset_id or preset_id in result:
                preset_id = uuid4().hex
            result[preset_id] = StylePreset(
                name=name,
                group=str(value.group).strip(),
                scheme=deepcopy(value.scheme),
                preset_id=preset_id,
                source_type=str(value.source_type).strip(),
                source_data=deepcopy(value.source_data),
                reference_height=value.reference_height,
            )
        elif isinstance(value, SubtitleStyleScheme):
            name = fallback
            if not name:
                continue
            preset_id = fallback if fallback not in result else uuid4().hex
            result[preset_id] = StylePreset(
                name=name,
                scheme=deepcopy(value),
                preset_id=preset_id,
            )
    return result


def _new_preset_id(presets: dict[str, StylePreset], preferred: str = "") -> str:
    candidate = str(preferred).strip()
    if candidate and candidate not in presets:
        return candidate
    while True:
        candidate = uuid4().hex
        if candidate not in presets:
            return candidate


def _preset_ids_for_pair(
    presets: dict[str, StylePreset], name: str, group: str
) -> list[str]:
    normalized_name = str(name).strip()
    normalized_group = str(group).strip()
    return [
        preset_id
        for preset_id, preset in presets.items()
        if preset.name == normalized_name and preset.group == normalized_group
    ]


def _confirm_preset_overwrite(
    parent: QWidget, existing: StylePreset, target_label: str
) -> str:
    """Ask how to handle a save that collides with an existing preset."""
    group_text = existing.group or t("未分组")
    choice = fluent_choice(
        parent,
        t("同名样式预设"),
        t("样式预设“{name}”已存在，位于“{group_text}”。\n是否用当前目标“{target_label}”的样式覆盖它？", name=existing.name, group_text=group_text, target_label=target_label),
        (t("覆盖现有预设"), t("返回修改名称"), t("取消")),
        default=2,
    )
    if choice == 0:
        return "overwrite"
    if choice == 1:
        return "rename"
    return "cancel"


def role_preset_scheme(
    scheme: SubtitleStyleScheme, target_height: int
) -> SubtitleStyleScheme:
    """Detach a role scheme and store it at the library's reference height."""
    return rescale_scheme_font_sizes(
        copy_preset_appearance(scheme), target_height, PRESET_REFERENCE_HEIGHT
    )


ROLE_SAVE_OVERWRITE = "overwrite"
ROLE_SAVE_RENAME = "rename"
ROLE_SAVE_SKIP = "skip"


@dataclass(frozen=True)
class RolePresetSaveEntry:
    """What saving one project role into a preset group would do.

    ``action`` is ``new`` (no preset of that name in the group), ``overwrite``,
    ``rename`` (saved beside the existing preset as ``preset_name``), ``skip``
    (name taken and the batch chose to skip) or ``same`` (the existing preset
    already holds exactly this scheme, so nothing needs to be written).
    """

    role_name: str
    action: str
    preset_name: str


@dataclass(frozen=True)
class RolePresetSaveResult:
    presets: dict[str, StylePreset]
    group: str
    created: int
    overwritten: int
    skipped: int
    saved_ids: tuple[str, ...]


def _preset_holds_scheme(preset: StylePreset, scheme: SubtitleStyleScheme) -> bool:
    # N3 templates keep their payload as the authority; replacing one with a
    # plain saved scheme is a real change even when the cached scheme matches.
    return (
        not preset.source_type
        and preset.reference_height == PRESET_REFERENCE_HEIGHT
        and preset.scheme == scheme
    )


def plan_role_preset_saves(
    presets: dict[str, StylePreset],
    role_schemes: dict[str, SubtitleStyleScheme],
    group: str,
    conflict: str = ROLE_SAVE_OVERWRITE,
) -> list[RolePresetSaveEntry]:
    """Plan saving every role (already at reference height) into ``group``."""
    group = str(group).strip()
    taken = {preset.name for preset in presets.values() if preset.group == group}
    taken.update(role_schemes)
    entries: list[RolePresetSaveEntry] = []
    for role_name, scheme in role_schemes.items():
        matches = _preset_ids_for_pair(presets, role_name, group)
        if not matches:
            entries.append(RolePresetSaveEntry(role_name, "new", role_name))
        elif _preset_holds_scheme(presets[matches[0]], scheme):
            entries.append(RolePresetSaveEntry(role_name, "same", role_name))
        elif conflict == ROLE_SAVE_RENAME:
            suffix = 2
            while f"{role_name} ({suffix})" in taken:
                suffix += 1
            name = f"{role_name} ({suffix})"
            taken.add(name)
            entries.append(RolePresetSaveEntry(role_name, ROLE_SAVE_RENAME, name))
        elif conflict == ROLE_SAVE_SKIP:
            entries.append(RolePresetSaveEntry(role_name, ROLE_SAVE_SKIP, role_name))
        else:
            entries.append(
                RolePresetSaveEntry(role_name, ROLE_SAVE_OVERWRITE, role_name)
            )
    return entries


def apply_role_preset_saves(
    presets: dict[str, StylePreset],
    entries: list[RolePresetSaveEntry],
    role_schemes: dict[str, SubtitleStyleScheme],
    group: str,
    selected: set[str],
) -> RolePresetSaveResult:
    """Write the selected planned roles into a detached copy of the library.

    Overwrites keep the preset's stable ID and list position; new presets are
    appended in project role order.
    """
    group = str(group).strip()
    result = _normalize_style_presets(presets)
    created = overwritten = 0
    saved_ids: list[str] = []
    for entry in entries:
        if entry.role_name not in selected or entry.action in ("same", ROLE_SAVE_SKIP):
            continue
        scheme = role_schemes.get(entry.role_name)
        if scheme is None:
            continue
        matches = (
            _preset_ids_for_pair(result, entry.preset_name, group)
            if entry.action == ROLE_SAVE_OVERWRITE
            else []
        )
        if matches:
            preset_id = matches[0]
            for duplicate_id in matches[1:]:
                result.pop(duplicate_id, None)
            overwritten += 1
        else:
            preset_id = _new_preset_id(result)
            created += 1
        result[preset_id] = StylePreset(
            name=entry.preset_name,
            group=group,
            scheme=deepcopy(scheme),
            preset_id=preset_id,
            reference_height=PRESET_REFERENCE_HEIGHT,
        )
        saved_ids.append(preset_id)
    return RolePresetSaveResult(
        presets=result,
        group=group,
        created=created,
        overwritten=overwritten,
        skipped=len(entries) - created - overwritten,
        saved_ids=tuple(saved_ids),
    )


def role_preset_save_summary(result: RolePresetSaveResult) -> str:
    """Localized one-line outcome for the success notification."""
    parts = []
    if result.created:
        parts.append(t("新建 {count} 个", count=result.created))
    if result.overwritten:
        parts.append(t("覆盖 {count} 个", count=result.overwritten))
    if result.skipped:
        parts.append(t("跳过 {count} 个", count=result.skipped))
    group_text = result.group or t("未分组")
    return t(
        "已保存到“{group}”：{details}",
        group=group_text,
        details=t("，").join(parts),
    )


class _StylePresetDetailsDialog(PropertyDialog):
    """Fluent form for a preset name and optional organizational group."""

    def __init__(
        self,
        *,
        name: str,
        group: str,
        groups: list[str],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent.window() if parent is not None else None)
        bind(self.setWindowTitle, "保存到软件预设库")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumWidth(440)
        layout = dialog_layout(self)
        hint = caption(CaptionLabel("保存后可在其他项目中复用该角色方案。", self))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        layout.addWidget(caption(BodyLabel("预设名称", self)))
        self.name_edit = FluentLineEdit(self)
        self.name_edit.setText(name)
        bind(self.name_edit.setPlaceholderText, "输入唯一的预设名称")
        self.name_edit.selectAll()
        layout.addWidget(self.name_edit)

        layout.addWidget(caption(BodyLabel("分组", self)))
        self.group_combo = FluentEditableComboBox(self)
        self.group_combo.setClearButtonEnabled(True)
        bind(self.group_combo.setPlaceholderText, "留空则归入未分组")
        for value in groups:
            if value:
                self.group_combo.addItem(value)
        self.group_combo.setText(group)
        layout.addWidget(self.group_combo)

        button_row, self.ok_button, _cancel_button = fluent_button_row(
            self, ok_text=t("保存"), cancel_text=t("取消")
        )
        layout.addLayout(button_row)
        self.name_edit.textChanged.connect(
            lambda text: self.ok_button.setEnabled(bool(text.strip()))
        )
        self.ok_button.setEnabled(bool(name.strip()))

    def details(self) -> tuple[str, str]:
        return self.name_edit.text().strip(), self.group_combo.text().strip()


class _RolePresetGroupDialog(PropertyDialog):
    """Resolve cross-group preset-name collisions one imported role at a time."""

    def __init__(
        self,
        candidates: dict[str, list[StylePreset]],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent.window() if parent is not None else None)
        bind(self.setWindowTitle, "选择角色预设分组")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumWidth(520)
        self._combos: dict[str, FluentComboBox] = {}

        layout = dialog_layout(self, heading=True)
        prompt = caption(BodyLabel(
            "多个分组中存在以下角色，请分别选择想要应用的分组。", self
        ))
        prompt.setWordWrap(True)
        layout.addWidget(prompt)

        rows = QWidget(self)
        grid = QGridLayout(rows)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.addWidget(caption(CaptionLabel("角色", rows)), 0, 0)
        grid.addWidget(caption(CaptionLabel("应用分组", rows)), 0, 1)
        for row, (role_name, presets) in enumerate(candidates.items(), start=1):
            grid.addWidget(BodyLabel(role_name, rows), row, 0)
            combo = FluentComboBox(rows)
            combo.setMinimumWidth(260)
            add_choice(combo, "请选择分组", userData=None)
            for preset in presets:
                if preset.group:
                    combo.addItem(preset.group, userData=preset.preset_id)
                else:
                    add_choice(combo, "（未分组）", userData=preset.preset_id)
            combo.currentIndexChanged.connect(self._sync_apply_enabled)
            grid.addWidget(combo, row, 1)
            self._combos[role_name] = combo
        grid.setColumnStretch(1, 1)
        layout.addWidget(rows)

        button_row, self.apply_button, _cancel_button = fluent_button_row(
            self, ok_text=t("应用"), cancel_text=t("取消")
        )
        layout.addLayout(button_row)
        self._sync_apply_enabled()

    def _sync_apply_enabled(self, *_args: Any) -> None:
        self.apply_button.setEnabled(
            bool(self._combos)
            and all(combo.currentData() is not None for combo in self._combos.values())
        )

    def selected_preset_ids(self) -> dict[str, str]:
        return {
            role_name: str(combo.currentData())
            for role_name, combo in self._combos.items()
            if combo.currentData() is not None
        }


def _status_colors(action: str) -> tuple[str, str]:
    """(text, background) for a role save status chip in the current theme."""
    colors = palette()
    dark = bool(getattr(colors, "is_dark", False))
    if action == "new":
        return (
            getattr(colors, "success_text", "#146B49"),
            getattr(colors, "success_bg", "#E3F5EB"),
        )
    if action == ROLE_SAVE_OVERWRITE:
        return ("#F5C46B", "#3D3220") if dark else ("#8A5300", "#FFF1D6")
    if action == ROLE_SAVE_RENAME:
        return (
            getattr(colors, "processing_text", "#2154A5"),
            getattr(colors, "processing_bg", "#E6F0FF"),
        )
    return colors.text_secondary, "transparent"


class SaveRolesToPresetsDialog(PropertyDialog):
    """Save every project role into one preset group in a single step.

    The status of each role (new / overwrite / rename / skip / unchanged) is
    shown before saving, so the batch never asks role by role.
    """

    _ROW_HEIGHT = 36
    _MAX_VISIBLE_ROWS = 8

    def __init__(
        self,
        role_schemes: dict[str, SubtitleStyleScheme],
        presets: dict[str, StylePreset],
        *,
        default_group: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent.window() if parent is not None else None)
        bind(self.setWindowTitle, "保存角色到样式预设库")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumWidth(600)
        self._role_schemes = {
            name: deepcopy(scheme) for name, scheme in role_schemes.items()
        }
        self._presets = _normalize_style_presets(presets)
        self._entries: list[RolePresetSaveEntry] = []
        self._result: Optional[RolePresetSaveResult] = None
        self._checks: dict[str, FluentCheckBox] = {}
        self._status_labels: dict[str, QLabel] = {}

        layout = dialog_layout(self, heading=True)
        hint = caption(CaptionLabel("保存后可在其他项目中整套导入这些角色。", self))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        layout.addWidget(caption(BodyLabel("分组", self)))
        self.group_combo = FluentEditableComboBox(self)
        self.group_combo.setClearButtonEnabled(True)
        bind(self.group_combo.setPlaceholderText, "留空则归入未分组")
        for value in sorted({p.group for p in self._presets.values() if p.group}):
            self.group_combo.addItem(value)
        self.group_combo.setText(str(default_group).strip())
        self.group_combo.textChanged.connect(self._refresh)
        self.group_combo.currentTextChanged.connect(self._refresh)
        layout.addWidget(self.group_combo)
        self._group_hint = CaptionLabel("", self)
        themed(self._group_hint, lambda: f"color: {palette().text_secondary};")
        layout.addWidget(self._group_hint)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(caption(BodyLabel("角色", self)))
        header.addStretch(1)
        self._select_all_btn = caption(FluentPushButton("全选", self))
        self._select_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        self._clear_btn = caption(FluentPushButton("取消全选", self))
        self._clear_btn.clicked.connect(lambda: self._set_all_checked(False))
        self._selection_stats = CaptionLabel("", self)
        header.addWidget(self._select_all_btn)
        header.addWidget(self._clear_btn)
        header.addWidget(self._selection_stats)
        layout.addLayout(header)

        self._rows_area = FluentScrollArea(self)
        self._rows_area.setWidgetResizable(True)
        self._rows_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._rows_area.enableTransparentBackground()
        self._rows_area.setFrameShape(QFrame.Shape.NoFrame)
        rows = QWidget(self._rows_area)
        rows.setObjectName("RolePresetRows")
        themed(
            rows,
            lambda: (
                "QWidget#RolePresetRows { background: transparent; "
                f"border: 1px solid {palette().card_border}; border-radius: 6px; }}"
            ),
        )
        rows_layout = QVBoxLayout(rows)
        rows_layout.setContentsMargins(10, 4, 18, 4)
        rows_layout.setSpacing(0)
        for role_name, scheme in self._role_schemes.items():
            row = QWidget(rows)
            row.setFixedHeight(self._ROW_HEIGHT)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(10)
            # Role names are user data: never route them through translation.
            check = FluentCheckBox(role_name, row)
            check.setChecked(True)
            check.toggled.connect(self._refresh_summary)
            swatch = QLabel(row)
            swatch.setPixmap(_scheme_icon(scheme).pixmap(QSize(50, 22)))
            swatch.setToolTip(scheme_color_tooltip(scheme))
            status = QLabel(row)
            status.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row_layout.addWidget(swatch)
            row_layout.addWidget(check, 1)
            row_layout.addWidget(status, 0, Qt.AlignmentFlag.AlignVCenter)
            rows_layout.addWidget(row)
            self._checks[role_name] = check
            self._status_labels[role_name] = status
        rows_layout.addStretch(1)
        self._rows_area.setWidget(rows)
        visible = max(1, min(len(self._role_schemes), self._MAX_VISIBLE_ROWS))
        self._rows_area.setFixedHeight(visible * self._ROW_HEIGHT + 10)
        layout.addWidget(self._rows_area)

        layout.addWidget(caption(BodyLabel("同名预设", self)))
        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(20)
        self._mode_group = QButtonGroup(self)
        self._mode_buttons: dict[str, FluentRadioButton] = {}
        for mode, label in (
            (ROLE_SAVE_OVERWRITE, "覆盖"),
            (ROLE_SAVE_RENAME, "自动改名"),
            (ROLE_SAVE_SKIP, "跳过"),
        ):
            button = caption(FluentRadioButton(label, self))
            self._mode_group.addButton(button)
            self._mode_buttons[mode] = button
            mode_row.addWidget(button)
        mode_row.addStretch(1)
        self._mode_buttons[ROLE_SAVE_OVERWRITE].setChecked(True)
        for button in self._mode_buttons.values():
            button.toggled.connect(lambda checked: checked and self._refresh())
        layout.addLayout(mode_row)

        self._summary = CaptionLabel("", self)
        self._summary.setWordWrap(False)
        button_row, self.save_button, _cancel = fluent_button_row(
            self, ok_text=t("保存"), cancel_text=t("取消")
        )
        button_row.insertWidget(0, self._summary, 1)
        layout.addLayout(button_row)
        self._refresh()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and self._checks:
            self._refresh()

    def group(self) -> str:
        return self.group_combo.text().strip()

    def conflict_mode(self) -> str:
        for mode, button in self._mode_buttons.items():
            if button.isChecked():
                return mode
        return ROLE_SAVE_OVERWRITE

    def entries(self) -> list[RolePresetSaveEntry]:
        return list(self._entries)

    def selected_roles(self) -> set[str]:
        return {
            name
            for name, check in self._checks.items()
            if check.isEnabled() and check.isChecked()
        }

    def save_result(self) -> Optional[RolePresetSaveResult]:
        return self._result

    def accept(self) -> None:
        self._result = apply_role_preset_saves(
            self._presets,
            self._entries,
            self._role_schemes,
            self.group(),
            self.selected_roles(),
        )
        super().accept()

    def _set_all_checked(self, checked: bool) -> None:
        for check in self._checks.values():
            if check.isEnabled():
                check.blockSignals(True)
                check.setChecked(checked)
                check.blockSignals(False)
        self._refresh_summary()

    def _refresh(self, *_args: Any) -> None:
        group = self.group()
        self._entries = plan_role_preset_saves(
            self._presets, self._role_schemes, group, self.conflict_mode()
        )
        existing = sum(1 for p in self._presets.values() if p.group == group)
        if not group:
            self._group_hint.setText(
                t("保存到未分组（已有 {count} 个预设）", count=existing)
            )
        elif existing:
            self._group_hint.setText(
                t("分组“{group}”中已有 {count} 个预设", group=group, count=existing)
            )
        else:
            self._group_hint.setText(t("将新建分组“{group}”", group=group))
        for entry in self._entries:
            check = self._checks[entry.role_name]
            unchanged = entry.action == "same"
            if unchanged and check.isEnabled():
                check.blockSignals(True)
                check.setChecked(False)
                check.blockSignals(False)
            elif not unchanged and not check.isEnabled():
                check.blockSignals(True)
                check.setChecked(True)
                check.blockSignals(False)
            check.setEnabled(not unchanged)
            label = self._status_labels[entry.role_name]
            label.setText(self._status_text(entry))
            foreground, background = _status_colors(entry.action)
            label.setStyleSheet(
                f"color: {foreground}; background: {background};"
                "border-radius: 4px; padding: 2px 8px;"
            )
        self._refresh_summary()

    @staticmethod
    def _status_text(entry: RolePresetSaveEntry) -> str:
        if entry.action == "new":
            return t("新建")
        if entry.action == ROLE_SAVE_OVERWRITE:
            return t("将覆盖同组同名")
        if entry.action == ROLE_SAVE_RENAME:
            return t("另存为 {name}", name=entry.preset_name)
        if entry.action == ROLE_SAVE_SKIP:
            return t("同名，跳过")
        return t("内容相同，跳过")

    def _refresh_summary(self, *_args: Any) -> None:
        selected = self.selected_roles()
        created = overwritten = 0
        for entry in self._entries:
            if entry.role_name not in selected:
                continue
            if entry.action in ("new", ROLE_SAVE_RENAME):
                created += 1
            elif entry.action == ROLE_SAVE_OVERWRITE:
                overwritten += 1
        skipped = len(self._entries) - created - overwritten
        self._selection_stats.setText(
            t("已选 {checked_count}/{total}", checked_count=len(selected), total=len(self._checks))
        )
        parts = []
        if created:
            parts.append(t("新建 {count} 个", count=created))
        if overwritten:
            parts.append(t("覆盖 {count} 个", count=overwritten))
        if skipped:
            parts.append(t("跳过 {count} 个", count=skipped))
        if created or overwritten:
            self._summary.setText(t("将{details}", details=t("，").join(parts)))
        else:
            self._summary.setText(t("没有要保存的角色"))
        color = (
            _status_colors(ROLE_SAVE_OVERWRITE)[0]
            if overwritten
            else palette().text_secondary
        )
        self._summary.setStyleSheet(f"color: {color};")
        self.save_button.setEnabled(bool(created or overwritten))


class StylePresetManagerDialog(PropertyDialog):
    """Manage independent, grouped subtitle style presets."""

    presetLibraryChanged = Signal(dict)
    presetOrderChanged = Signal(list)

    def __init__(
        self,
        presets: dict[str, StylePreset | SubtitleStyleScheme],
        current_scheme: SubtitleStyleScheme,
        target_label: str,
        existing_role_names: Optional[set[str]] = None,
        target_height: int = 1080,
        lyrics_dir: Optional[Path] = None,
        preview_style: Optional[Style] = None,
        parent: Optional[QWidget] = None,
        *,
        suggested_preset_name: Optional[str] = None,
        role_schemes: Optional[dict[str, SubtitleStyleScheme]] = None,
        default_role_group: str = "",
    ) -> None:
        super().__init__(parent)
        bind(self.setWindowTitle, "样式预设库")
        # Project roles, already at the library's reference height.
        self._role_schemes = dict(role_schemes or {})
        self._default_role_group = str(default_role_group).strip()
        self.resize(640, 520)
        self._target_height = max(1, int(target_height))
        self._lyrics_dir = Path(lyrics_dir) if lyrics_dir is not None else None
        self._presets = {}
        for preset_id, preset in _normalize_style_presets(presets).items():
            resolved, _warnings = resolve_n3_template_preset(
                preset,
                target_height=self._target_height,
                lyrics_dir=self._lyrics_dir,
            )
            resolved.preset_id = preset_id
            self._presets[preset_id] = resolved
        self._current_scheme = deepcopy(current_scheme)
        self._target_label = target_label
        self._suggested_preset_name = (
            suggested_preset_name if suggested_preset_name is not None
            else "" if target_label == "全局默认" else target_label
        )
        self._existing_role_names = set(existing_role_names or set())
        self._applied_scheme: Optional[SubtitleStyleScheme] = None
        self._imported_schemes: dict[str, StylePreset] = {}
        self._overwritten_role_names: set[str] = set()
        self._preview_base_style = preview_style if preview_style is not None else Style()
        self._hover_preview: Optional[_PresetStylePreviewTip] = None
        self._hover_preview_id: Optional[str] = None
        self._previewed_preset: Optional[StylePreset] = None
        self._hover_preview_timer = QTimer(self)
        self._hover_preview_timer.setSingleShot(True)
        self._hover_preview_timer.setInterval(300)
        self._hover_preview_timer.timeout.connect(self._show_hovered_preset_preview)

        layout = dialog_layout(self)

        title = caption(SubtitleLabel("样式预设库", self))
        themed(
            title,
            lambda: (
                f"color: {palette().title_text};"
                "font-size: 15pt;"
                "font-weight: 600;"
            ),
        )
        layout.addWidget(title)
        target = BodyLabel(self)
        bind(target.setText, "当前目标：{target_label}", target_label=target_label)
        layout.addWidget(target)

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

        self._preset_list = _ReorderablePresetList(self)
        self._preset_list.setIconSize(QSize(50, 22))
        self._preset_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._preset_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._preset_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._preset_list.currentItemChanged.connect(lambda _cur, _old: self._sync_buttons())
        self._preset_list.itemChanged.connect(self._on_preset_item_changed)
        self._preset_list.model().rowsMoved.connect(self._on_preset_rows_moved)
        # 点行空白切换勾选（与布局预设库一致）；点勾选框本身由 Qt 原生处理。
        self._preset_list.itemClicked.connect(self._on_preset_row_clicked)
        self._preset_list.viewport().installEventFilter(self)
        self._preset_list.verticalScrollBar().valueChanged.connect(self._hide_preset_preview)
        self._preset_list.horizontalScrollBar().valueChanged.connect(self._hide_preset_preview)
        layout.addWidget(self._preset_list, 1)
        layout.addWidget(caption(CaptionLabel("拖动排序 · 色块：左侧走字前 / 右侧走字后", self)))

        selection_row = QHBoxLayout()
        selection_row.setContentsMargins(0, 0, 0, 0)
        self._select_all_btn = caption(FluentPushButton("全选当前结果", self))
        self._select_all_btn.clicked.connect(self._select_all_visible)
        self._clear_selection_btn = caption(FluentPushButton("全部取消", self))
        self._clear_selection_btn.clicked.connect(self._clear_checks)
        self._selection_stats = CaptionLabel("", self)
        selection_row.addWidget(self._select_all_btn)
        selection_row.addWidget(self._clear_selection_btn)
        selection_row.addStretch(1)
        selection_row.addWidget(self._selection_stats)
        layout.addLayout(selection_row)

        self._empty_label = caption(BodyLabel("暂无预设。可以把当前样式保存为新预设。", self))
        layout.addWidget(self._empty_label)

        edit_row = QHBoxLayout()
        edit_row.setContentsMargins(0, 0, 0, 0)
        edit_row.setSpacing(8)
        self._import_n3_btn = caption(FluentPushButton("从 N3 导入", self))
        self._import_n3_btn.clicked.connect(self._on_import_n3)
        self._save_current_btn = caption(FluentPushButton("保存当前样式为预设", self))
        self._save_current_btn.clicked.connect(self._on_save_current)
        self._save_roles_btn = caption(FluentPushButton("保存全部角色…", self))
        self._save_roles_btn.clicked.connect(self._on_save_all_roles)
        self._save_roles_btn.setEnabled(bool(self._role_schemes))
        if not self._role_schemes:
            bind(self._save_roles_btn.setToolTip, "当前项目还没有角色")
        self._rename_btn = caption(FluentPushButton("重命名", self))
        self._rename_btn.clicked.connect(self._on_rename)
        self._set_group_btn = caption(FluentPushButton("设置分组", self))
        self._set_group_btn.clicked.connect(self._on_set_group)
        self._delete_btn = caption(FluentPushButton("删除", self))
        self._delete_btn.clicked.connect(self._on_delete)
        edit_row.addWidget(self._import_n3_btn)
        edit_row.addWidget(self._save_current_btn)
        edit_row.addWidget(self._save_roles_btn)
        edit_row.addWidget(self._rename_btn)
        edit_row.addWidget(self._set_group_btn)
        edit_row.addWidget(self._delete_btn)
        layout.addLayout(edit_row)

        self._apply_btn = caption(FluentPushButton("应用到当前目标", self))
        self._apply_btn.clicked.connect(self._on_apply)
        self._import_btn = caption(FluentPrimaryPushButton("导入选中项为项目角色", self))
        self._import_btn.clicked.connect(self._on_import_selected)
        close_btn = caption(FluentPushButton("关闭", self))
        close_btn.clicked.connect(self.accept)
        layout.addLayout(dialog_actions(self._apply_btn, self._import_btn, close_btn))

        self._populate_list()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self._preset_list.viewport():
            kind = event.type()
            if kind == QEvent.Type.ToolTip:
                # Item tooltips remain available to accessibility clients, but
                # the visual tooltip is the glyph sample rather than hex text.
                event.accept()
                return True
            if kind == QEvent.Type.MouseMove:
                if event.buttons() == Qt.MouseButton.NoButton:
                    self._track_preset_hover(event.position().toPoint())
                else:
                    self._hide_preset_preview()
            elif kind in {
                QEvent.Type.Leave, QEvent.Type.MouseButtonPress,
                QEvent.Type.Wheel, QEvent.Type.Hide, QEvent.Type.DragEnter,
            }:
                self._hide_preset_preview()
        return super().eventFilter(watched, event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._hide_preset_preview()
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            self._hide_preset_preview()
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "_preset_list"):
            blocked = self._preset_list.blockSignals(True)
            try:
                for row in range(self._preset_list.count()):
                    item = self._preset_list.item(row)
                    preset = self._presets.get(item.data(Qt.ItemDataRole.UserRole))
                    if preset is not None:
                        self._set_row_caption(item, preset)
            finally:
                self._preset_list.blockSignals(blocked)


    def _track_preset_hover(self, position: QPoint) -> None:
        item = self._preset_list.itemAt(position)
        preset_id = str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None
        if preset_id == self._hover_preview_id:
            return
        self._hide_preset_preview()
        if preset_id is not None:
            self._hover_preview_id = preset_id
            self._hover_preview_timer.start()

    def _hide_preset_preview(self, *_args: Any) -> None:
        self._hover_preview_timer.stop()
        self._hover_preview_id = None
        if self._hover_preview is not None:
            self._hover_preview.hide()

    def _show_hovered_preset_preview(self) -> None:
        if not self.isVisible() or QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return
        view = self._preset_list.viewport()
        item = self._preset_list.itemAt(view.mapFromGlobal(QCursor.pos()))
        if item is None or item.isHidden():
            return
        preset_id = str(item.data(Qt.ItemDataRole.UserRole))
        preset = self._presets.get(preset_id)
        if preset_id != self._hover_preview_id or preset is None:
            return
        if self._hover_preview is None:
            self._hover_preview = _PresetStylePreviewTip(self)
        if self._previewed_preset is not preset:
            resolved = resolve_preset_for_target(preset, target_height=self._target_height, lyrics_dir=self._lyrics_dir)
            style = replace(self._preview_base_style, custom_style_schemes={"__preset_preview__": resolved.scheme}, singer_style_overrides={})
            self._hover_preview.set_preset(preset.name, style)
            self._previewed_preset = preset
        self._hover_preview.position_at(view, self._preset_list.visualItemRect(item))
        self._hover_preview.show()

    def preset_schemes(self) -> dict[str, StylePreset]:
        return _normalize_style_presets(self._presets)

    def _emit_preset_library_changed(self) -> None:
        """Publish library edits immediately instead of waiting for dialog close."""
        self.presetLibraryChanged.emit(self.preset_schemes())

    def applied_scheme(self) -> Optional[SubtitleStyleScheme]:
        if self._applied_scheme is None:
            return None
        return deepcopy(self._applied_scheme)

    def imported_schemes(self) -> dict[str, StylePreset]:
        return _normalize_style_presets(self._imported_schemes)

    def overwritten_role_names(self) -> set[str]:
        """Project roles the user agreed to overwrite with imported presets."""
        return set(self._overwritten_role_names)

    def _confirm_role_overwrite(self, names: list[str]) -> str:
        shown = t("、").join(names[:8])
        if len(names) > 8:
            shown += t(" 等 {count} 个", count=len(names))
        choice = fluent_choice(
            self,
            t("覆盖同名角色"),
            t(
                "项目中已有以下角色：{names}\n覆盖后，这些角色的字体、配色和描边会换成预设中的样式，歌词中对它们的引用保持不变。",
                names=shown,
            ),
            (t("覆盖这些角色"), t("跳过同名角色"), t("取消")),
            default=2,
        )
        if choice == 0:
            return "overwrite"
        if choice == 1:
            return "skip"
        return "cancel"

    def add_preset(self, name: str, group: str = "", *, overwrite: bool = False) -> bool:
        name = str(name).strip()
        group = str(group).strip()
        if not name:
            return False
        matches = _preset_ids_for_pair(self._presets, name, group)
        if matches and not overwrite:
            return False
        preset_id = matches[0] if matches else _new_preset_id(self._presets, name)
        self._presets[preset_id] = StylePreset(
            name=name,
            group=group,
            # 预设库统一存基准高度的值：库是跨项目共享的，记录像素对应的
            # 高度后，应用到任意输出高度的项目都能等比还原。
            scheme=role_preset_scheme(self._current_scheme, self._target_height),
            preset_id=preset_id,
            reference_height=PRESET_REFERENCE_HEIGHT,
        )
        self._populate_list(selected=preset_id)
        self._emit_preset_library_changed()
        return True

    def _populate_list(
        self,
        selected: Optional[str] = None,
    ) -> None:
        self._hide_preset_preview()
        checked = set(self._checked_names()) if self._preset_list.count() else set()
        current = selected or self._selected_name()
        self._refresh_group_filter()
        self._preset_list.blockSignals(True)
        self._preset_list.clear()
        for preset_id, preset in self._presets.items():
            item = QListWidgetItem()
            self._set_row_caption(item, preset)
            item.setIcon(_scheme_icon(preset.scheme))
            item.setData(Qt.ItemDataRole.UserRole, preset_id)
            item.setData(Qt.ItemDataRole.UserRole + 1, preset.group)
            # Only insert between rows; dropping onto a row must not replace it.
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)
            # 同名角色也能勾选（导入时统一确认是否覆盖）；标题不是歌词角色。
            if preset.name != TITLE_SCHEME_NAME:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked
                    if preset_id in checked
                    else Qt.CheckState.Unchecked
                )
            else:
                item.setCheckState(Qt.CheckState.Unchecked)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            self._preset_list.addItem(item)
            if current == preset_id:
                self._preset_list.setCurrentItem(item)
        self._preset_list.blockSignals(False)
        if self._preset_list.currentItem() is None and self._preset_list.count() > 0:
            self._preset_list.setCurrentRow(0)
        self._apply_filter()
        self._sync_buttons()

    def _refresh_group_filter(self) -> None:
        current = self._group_filter.currentData()
        groups = sorted({preset.group for preset in self._presets.values() if preset.group})
        has_ungrouped = any(not preset.group for preset in self._presets.values())
        blocked = self._group_filter.blockSignals(True)
        self._group_filter.clear()
        add_choice(self._group_filter, "全部分组", userData=None)
        if has_ungrouped:
            add_choice(self._group_filter, "（未分组）", userData=_PRESET_NO_GROUP)
        for group in groups:
            self._group_filter.addItem(group, userData=group)
        index = self._group_filter.findData(current)
        self._group_filter.setCurrentIndex(index if index >= 0 else 0)
        self._group_filter.blockSignals(blocked)

    def _apply_filter(self, *_args: Any) -> None:
        self._hide_preset_preview()
        needle = self._filter_edit.text().strip().lower()
        group_filter = self._group_filter.currentData()
        visible_count = 0
        for i in range(self._preset_list.count()):
            item = self._preset_list.item(i)
            preset_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
            preset = self._presets.get(preset_id)
            name = preset.name if preset is not None else ""
            group = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
            name_matches = not needle or needle in name.lower()
            if group_filter == _PRESET_NO_GROUP:
                group_matches = not group
            else:
                group_matches = group_filter is None or group == str(group_filter)
            visible = name_matches and group_matches
            item.setHidden(not visible)
            if visible:
                visible_count += 1
        current = self._preset_list.currentItem()
        if current is not None and current.isHidden():
            replacement = next(
                (
                    self._preset_list.item(index)
                    for index in range(self._preset_list.count())
                    if not self._preset_list.item(index).isHidden()
                ),
                None,
            )
            self._preset_list.setCurrentItem(replacement)
        self._empty_label.setVisible(visible_count == 0)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        current = self._selected_name()
        checked_count = len(self._checked_names())
        has_batch_target = checked_count > 0 or current is not None
        self._apply_btn.setEnabled(current is not None)
        self._import_btn.setEnabled(checked_count > 0)
        self._rename_btn.setEnabled(current is not None)
        self._set_group_btn.setEnabled(has_batch_target)
        self._delete_btn.setEnabled(has_batch_target)
        bind(self._selection_stats.setText,
            t("已选 {checked_count}/{total}", checked_count=checked_count, total=self._preset_list.count())
        )

    def _set_row_caption(self, item, preset: StylePreset) -> None:
        group_text = f" [{preset.group}]" if preset.group else ""
        existing_text = (
            t("  （同名角色）")
            if preset.name in self._existing_role_names
            else ""
        )
        item.setText(
            f"{preset.name}{group_text}{existing_text}    "
            f"{self._scheme_summary(preset.scheme)}"
        )
        tooltip = f"{preset.name}\n{scheme_color_tooltip(preset.scheme)}"
        if existing_text:
            tooltip += t("\n项目中有同名角色。勾选后导入，可以选择用预设覆盖该角色。")
        item.setToolTip(tooltip)

    def _on_preset_item_changed(self, item: QListWidgetItem) -> None:
        """勾选预设时同步「应用」所使用的当前行。

        复选框原本只服务于批量导入，而「应用到当前目标」只读
        ``currentItem()``。Qt 点击复选框不会自动切换 current item，
        导致界面勾选 B 却应用了旧高亮项 A。
        """
        if item.checkState() == Qt.CheckState.Checked:
            self._preset_list.setCurrentItem(item)
        self._sync_buttons()

    def _on_preset_rows_moved(self, *_args: Any) -> None:
        """Adopt the list's stable-ID order without rebuilding checked items.

        Hidden rows remain in the model, so filtering preserves their relative
        order while the dragged preset moves before/after a visible neighbour.
        """
        self._hide_preset_preview()
        order = [
            str(self._preset_list.item(row).data(Qt.ItemDataRole.UserRole))
            for row in range(self._preset_list.count())
        ]
        if order == list(self._presets) or set(order) != set(self._presets):
            return
        self._presets = {preset_id: self._presets[preset_id] for preset_id in order}
        # A reorder changes identities' positions only. Publishing full schemes
        # would deepcopy the library repeatedly and save settings during drop.
        self.presetOrderChanged.emit(order)

    def _on_preset_row_clicked(self, item: QListWidgetItem) -> None:
        """点行内空白/文字区域切换勾选（与布局预设库同理）。

        点勾选框本身时 Qt 已原生切换，这里必须跳过，否则会切两次回到原状。
        Fluent delegate 的勾选框固定在 ``rect.x()+15`` 起 19px（见
        ``ListItemDelegate._drawCheckBox``）。
        """

        if item is None or self._preset_list.drag_started:
            return
        # 「项目中已存在」的条目明确不可勾选（无 ItemIsUserCheckable）：
        # 行点击必须遵守该状态，否则会写出一个「全选/全部取消」都管不到的
        # 勾选（它们只遍历可勾选条目），已选统计也会虚高。
        if not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return
        pos = self._preset_list.viewport().mapFromGlobal(QCursor.pos())
        rect = self._preset_list.visualItemRect(item)
        checkbox_left = rect.left() + 15
        if checkbox_left - 4 <= pos.x() <= checkbox_left + 23:
            return
        item.setCheckState(
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )

    def _selected_name(self) -> Optional[str]:
        item = self._preset_list.currentItem()
        if item is None:
            return None
        name = item.data(Qt.ItemDataRole.UserRole)
        return str(name) if name is not None else None

    def _checked_names(self) -> list[str]:
        names: list[str] = []
        for index in range(self._preset_list.count()):
            item = self._preset_list.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                name = item.data(Qt.ItemDataRole.UserRole)
                if name is not None:
                    names.append(str(name))
        return names

    def _batch_names(self) -> list[str]:
        checked = self._checked_names()
        if checked:
            return checked
        current = self._selected_name()
        return [current] if current is not None else []

    def _select_all_visible(self) -> None:
        self._preset_list.blockSignals(True)
        for index in range(self._preset_list.count()):
            item = self._preset_list.item(index)
            if not item.isHidden() and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked)
        self._preset_list.blockSignals(False)
        self._sync_buttons()

    def _clear_checks(self) -> None:
        self._preset_list.blockSignals(True)
        for index in range(self._preset_list.count()):
            item = self._preset_list.item(index)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Unchecked)
        self._preset_list.blockSignals(False)
        self._sync_buttons()

    def _scheme_summary(self, scheme: SubtitleStyleScheme) -> str:
        font_size = scheme.font_size_px
        font = scheme.font_family or t("继承字体")
        size_text = f" {font_size}px" if font_size is not None else ""
        return f"{font}{size_text}"

    def _on_save_current(self) -> None:
        suggested_name = self._suggested_preset_name
        suggested_group = ""
        while True:
            details = self._prompt_preset_details(suggested_name, suggested_group)
            if details is None:
                return
            name, group = details
            if not name:
                InfoBar.warning(
                    title=t("未保存"), content=t("请输入预设名称。"), parent=self, duration=2000
                )
                suggested_group = group
                continue
            matches = _preset_ids_for_pair(self._presets, name, group)
            if not matches:
                self.add_preset(name, group)
                return
            decision = self._confirm_overwrite(matches[0])
            if decision == "overwrite":
                self.add_preset(name, group, overwrite=True)
                return
            if decision == "rename":
                suggested_name, suggested_group = name, group
                continue
            return

    def _on_save_all_roles(self) -> None:
        if not self._role_schemes:
            return
        dialog = SaveRolesToPresetsDialog(
            self._role_schemes,
            self._presets,
            default_group=self._default_role_group,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        result = dialog.save_result()
        if result is None or not result.saved_ids:
            return
        self.adopt_role_save_result(result)
        InfoBar.success(
            title=t("已保存到预设库"),
            content=role_preset_save_summary(result),
            parent=self,
            duration=3000,
        )

    def adopt_role_save_result(self, result: RolePresetSaveResult) -> None:
        """Show the saved group with the first saved preset selected."""
        self._presets = dict(result.presets)
        self._filter_edit.clear()
        self._populate_list(selected=result.saved_ids[0] if result.saved_ids else None)
        index = self._group_filter.findData(result.group or _PRESET_NO_GROUP)
        if index >= 0:
            self._group_filter.setCurrentIndex(index)
        self._emit_preset_library_changed()

    def _on_import_n3(self) -> None:
        discovered = find_n3_template_files()
        if discovered:
            choice = fluent_choice(
                self,
                t("从 N3 导入字体模板"),
                t("已自动发现 {count} 个有效扩展名的 N3 字体模板。请选择导入来源。", count=len(discovered)),
                (t("导入已发现模板"), t("选择模板文件"), t("选择模板目录"), t("取消")),
                default=0,
            )
            if choice == 0:
                selected: list[Path] = discovered
            elif choice == 1:
                selected = self._select_n3_template_files()
            elif choice == 2:
                selected = self._select_n3_template_directory()
            else:
                return
        else:
            choice = fluent_choice(
                self,
                t("从 N3 导入字体模板"),
                t("没有自动发现 N3 的 TemplateFont 目录，请手动选择模板文件或目录。"),
                (t("选择模板文件"), t("选择模板目录"), t("取消")),
                default=0,
            )
            if choice == 0:
                selected = self._select_n3_template_files()
            elif choice == 1:
                selected = self._select_n3_template_directory()
            else:
                return
        if not selected:
            return

        batch = load_n3_font_templates(
            selected,
            target_height=self._target_height,
            lyrics_dir=self._lyrics_dir,
        )
        if not batch.templates and not batch.failed:
            InfoBar.warning(
                title=t("没有可导入模板"),
                content=t("所选位置没有同步状态的 N3 字体模板。"),
                parent=self,
                duration=3500,
            )
            return

        conflicts = sorted(
            {
                (item.name, str(item.preset.group).strip())
                for item in batch.templates
                if _preset_ids_for_pair(
                    self._presets, item.name, str(item.preset.group).strip()
                )
            }
        )
        policy = "overwrite"
        if conflicts:
            shown = "、".join(
                f"{name} [{group}]" if group else name
                for name, group in conflicts[:5]
            )
            if len(conflicts) > 5:
                shown += t(" 等 {count} 项", count=len(conflicts))
            decision = fluent_choice(
                self,
                t("同名 N3 字体模板"),
                t("以下模板与预设库重名：{shown}\n请选择本批次统一处理方式。", shown=shown),
                (t("覆盖"), t("自动改名"), t("跳过"), t("取消导入")),
                default=2,
            )
            if decision == 0:
                policy = "overwrite"
            elif decision == 1:
                policy = "rename"
            elif decision == 2:
                policy = "skip"
            else:
                return

        merged = merge_n3_template_presets(
            self._presets, batch.templates, conflict_policy=policy
        )
        self._presets = merged.presets
        selected_id = merged.imported_ids[-1] if merged.imported_ids else None
        # Keep newly imported templates unchecked. Importing templates updates the
        # reusable preset library; creating project roles remains an explicit choice.
        self._populate_list(selected=selected_id)
        if merged.imported_ids:
            self._emit_preset_library_changed()

        warning_count = sum(len(item.warnings) for item in batch.templates)
        summary = (
            t("成功 {imported} 个，跳过 {skipped} 个，失败 {failed} 个", imported=len(merged.imported_names), skipped=len(batch.skipped) + len(merged.skipped_names), failed=len(batch.failed))
        )
        if batch.failed:
            details = "\n".join(t("{filename}：{reason}", filename=path.name, reason=localized_processing_message(reason)) for path, reason in batch.failed[:8])
            fluent_warning(
                self,
                t("N3 模板导入完成"),
                f"{summary}\n\n{details}",
                copyable=True,
            )
        elif warning_count:
            InfoBar.warning(
                title=t("N3 模板已导入"),
                content=t("{summary}；另有 {warning_count} 条素材或字段提示。", summary=summary, warning_count=warning_count),
                parent=self,
                duration=5000,
            )
        else:
            InfoBar.success(
                title=t("N3 模板已导入"), content=summary, parent=self, duration=3500
            )

    def _n3_dialog_start_directory(self) -> str:
        directories = default_n3_template_directories()
        return str(directories[0]) if directories else str(Path.home())

    def _select_n3_template_files(self) -> list[Path]:
        paths, _filter = QFileDialog.getOpenFileNames(
            self,
            t("选择 N3 字体模板"),
            self._n3_dialog_start_directory(),
            N3_TEMPLATE_FILTER,
        )
        return [Path(path) for path in paths]

    def _select_n3_template_directory(self) -> list[Path]:
        path = QFileDialog.getExistingDirectory(
            self,
            t("选择 N3 字体模板目录"),
            self._n3_dialog_start_directory(),
        )
        return [Path(path)] if path else []

    def _prompt_preset_details(
        self, suggested_name: str, suggested_group: str
    ) -> Optional[tuple[str, str]]:
        groups = [""] + sorted(
            {preset.group for preset in self._presets.values() if preset.group}
        )
        dialog = _StylePresetDetailsDialog(
            name=suggested_name,
            group=suggested_group,
            groups=groups,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.details()

    def _confirm_overwrite(self, preset_id: str) -> str:
        return _confirm_preset_overwrite(
            self, self._presets[preset_id], self._target_label
        )

    def _on_apply(self) -> None:
        preset_id = self._selected_name()
        if preset_id is None:
            InfoBar.warning(title=t("未选择"), content=t("请先选择一个预设。"), parent=self, duration=2000)
            return
        self._applied_scheme = resolve_preset_for_target(
            self._presets[preset_id],
            target_height=self._target_height,
            lyrics_dir=self._lyrics_dir,
        ).scheme
        self.accept()

    def _on_import_selected(self) -> None:
        preset_ids = self._checked_names()
        if not preset_ids:
            InfoBar.warning(title=t("未选择"), content=t("请先选择一个预设。"), parent=self, duration=2000)
            return
        selected_names = [
            self._presets[preset_id].name
            for preset_id in preset_ids
            if preset_id in self._presets
        ]
        duplicate_names = sorted(
            {name for name in selected_names if selected_names.count(name) > 1}
        )
        if duplicate_names:
            InfoBar.warning(
                title=t("存在同名预设"),
                content=(
                    t("同名预设不能同时导入为项目角色，请只选择其中一个：{names}", names="、".join(duplicate_names))
                ),
                parent=self,
                duration=3000,
            )
            return
        conflicts = [
            name for name in selected_names if name in self._existing_role_names
        ]
        overwritten: set[str] = set()
        if conflicts:
            decision = self._confirm_role_overwrite(conflicts)
            if decision == "cancel":
                return
            if decision == "overwrite":
                overwritten = set(conflicts)
            else:
                preset_ids = [
                    preset_id
                    for preset_id in preset_ids
                    if self._presets[preset_id].name not in self._existing_role_names
                ]
                if not preset_ids:
                    InfoBar.warning(
                        title=t("没有导入"),
                        content=t("选中的预设都与项目角色同名，已全部跳过。"),
                        parent=self,
                        duration=2500,
                    )
                    return
        self._overwritten_role_names = overwritten
        self._imported_schemes = {
            preset_id: resolve_preset_for_target(
                self._presets[preset_id],
                target_height=self._target_height,
                lyrics_dir=self._lyrics_dir,
            )
            for preset_id in preset_ids
            if preset_id in self._presets
        }
        self.accept()

    def _on_rename(self) -> None:
        preset_id = self._selected_name()
        if preset_id is None:
            return
        preset = self._presets[preset_id]
        old = preset.name
        new, ok = fluent_get_text(
            self,
            t("重命名样式预设"),
            t("预设名称"),
            text=old,
            placeholder=t("输入唯一的预设名称"),
        )
        if not ok:
            return
        new = new.strip()
        if not new or new == old:
            return
        if _preset_ids_for_pair(self._presets, new, preset.group):
            InfoBar.warning(
                title=t("名称已存在"),
                content=(
                    t("分组“{group}”中已经存在样式预设“{new}”。", group=preset.group or t("未分组"), new=new)
                ),
                parent=self,
                duration=2000,
            )
            return
        self._presets[preset_id] = StylePreset(
            name=new,
            group=preset.group,
            scheme=deepcopy(preset.scheme),
            preset_id=preset_id,
            source_type=preset.source_type,
            source_data=deepcopy(preset.source_data),
            reference_height=preset.reference_height,
        )
        self._populate_list(selected=preset_id)
        self._emit_preset_library_changed()

    def _on_set_group(self) -> None:
        preset_ids = self._batch_names()
        if not preset_ids:
            return
        groups = [""] + sorted(
            {preset.group for preset in self._presets.values() if preset.group}
        )
        current_group = (
            self._presets[preset_ids[0]].group if len(preset_ids) == 1 else ""
        )
        group, ok = fluent_get_editable_choice(
            self,
            t("设置分组"),
            t("分组（留空则移到未分组）"),
            groups,
            text=current_group,
            placeholder=t("留空则移到未分组"),
        )
        if not ok:
            return
        group = str(group).strip()
        selected = set(preset_ids)
        moved_names = [self._presets[preset_id].name for preset_id in preset_ids]
        duplicate_names = {name for name in moved_names if moved_names.count(name) > 1}
        conflicts = set(duplicate_names)
        for preset_id in preset_ids:
            preset = self._presets[preset_id]
            if any(
                other_id not in selected
                and other.name == preset.name
                and other.group == group
                for other_id, other in self._presets.items()
            ):
                conflicts.add(preset.name)
        if conflicts:
            InfoBar.warning(
                title=t("分组中存在同名预设"),
                content="、".join(sorted(conflicts)),
                parent=self,
                duration=2500,
            )
            return
        for preset_id in preset_ids:
            preset = self._presets.get(preset_id)
            if preset is not None:
                preset.group = group
        self._populate_list(selected=preset_ids[0])
        self._emit_preset_library_changed()

    def _on_delete(self) -> None:
        preset_ids = self._batch_names()
        if not preset_ids:
            return
        names = [self._presets[preset_id].name for preset_id in preset_ids]
        name_text = "、".join(names[:5])
        if len(names) > 5:
            name_text += t(" 等 {count} 个", count=len(names))
        confirmed = fluent_question(
            self,
            t("删除预设"),
            t("确定要从样式预设库删除“{name_text}”吗？\n当前工程中的同名角色和样式不会受到影响。", name_text=name_text),
            yes_text=t("删除"),
            no_text=t("取消"),
            default_cancel=True,
        )
        if not confirmed:
            return
        for preset_id in preset_ids:
            self._presets.pop(preset_id, None)
        self._populate_list()
        self._emit_preset_library_changed()


def _scheme_icon(scheme: SubtitleStyleScheme) -> QIcon:
    before, after = scheme_text_fills(scheme)
    pixmap = QPixmap(50, 22)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    paint_fill_swatch(painter, QRectF(1, 1, 22, 20), before)
    paint_fill_swatch(painter, QRectF(27, 1, 22, 20), after)
    painter.setPen(QColor(128, 128, 128, 160))
    painter.drawRect(0, 0, 23, 21)
    painter.drawRect(26, 0, 23, 21)
    painter.end()
    return swatch_icon_from_pixmap(pixmap)

