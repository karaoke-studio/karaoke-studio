"""Choose which properties to apply to the checked roles."""

from __future__ import annotations

from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QLayout, QVBoxLayout
from qfluentwidgets import CaptionLabel, CheckBox, PushButton, StrongBodyLabel

from ....settings.role_appearance import APPEARANCE_FIELDS, SCRIPT_GROUPS, appearance_fields
from ...dialogs.fluent_dialogs import FluentMultiChoiceDialog
from ..text import caption, t


class RoleAppearanceDialog(FluentMultiChoiceDialog):
    _MAX_VISIBLE_ROWS = 5

    def __init__(self, parent, source, roles, icons, *, font_mode: bool):
        super().__init__(
            t("应用到其他角色"), t("从「{target}」复制样式", target=source), roles,
            parent=parent, checked=[False] * len(roles), icons=icons, clear_text=t("取消全选"),
        )
        options = QVBoxLayout()
        options.setSpacing(8)
        self.layout().insertLayout(self.layout().indexOf(self._list), options)

        quick = QHBoxLayout()
        options.addLayout(quick)
        self.presets = {}
        for key, label, groups in (
            ("size", "仅字号", {"size"}),
            ("font", "字体和字号", {"font", "size"}),
            ("colors", "仅配色", {"colors"}),
            ("all", "全部外观", set(APPEARANCE_FIELDS)),
        ):
            button = caption(PushButton(label, self))
            button.clicked.connect(lambda _, selected=groups: self._choose(selected))
            quick.addWidget(button)
            self.presets[key] = button

        options.addWidget(caption(StrongBodyLabel("复制内容", self)))
        grid = QGridLayout()
        options.addLayout(grid)
        self.groups = {}
        for i, (key, label) in enumerate((
            ("font", "字体"), ("size", "字号"), ("weight", "字重与斜体"),
            ("stroke", "描边"), ("colors", "配色"), ("decoration", "发光与阴影"),
        )):
            box = caption(CheckBox(label, self))
            grid.addWidget(box, i // 3, i % 3)
            self.groups[key] = box

        options.addWidget(caption(StrongBodyLabel("应用范围", self)))
        scope = QHBoxLayout()
        options.addLayout(scope)
        self.subjects = {"main": caption(CheckBox("主文字", self)), "ruby": caption(CheckBox("注音", self))}
        self.scripts = {"japanese": caption(CheckBox("日文", self)), "latin": caption(CheckBox("英数", self))}
        for box in (*self.subjects.values(), *self.scripts.values()):
            box.setChecked(True)
            scope.addWidget(box)
        hint = caption(CaptionLabel("日文和英数共用配色、发光、阴影和描边柔化。", self))
        hint.setWordWrap(True)
        options.addWidget(hint)
        options.addWidget(caption(StrongBodyLabel("目标角色", self)))
        for box in (*self.groups.values(), *self.subjects.values(), *self.scripts.values()):
            box.toggled.connect(self._sync_footer)
        self._choose({"font", "size"} if font_mode else {"colors"})
        # Recalculate the minimum when longer translated buttons replace
        # the original captions while this dialog is open.
        self.layout().setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.resize(max(440, self.sizeHint().width()), self.sizeHint().height())

    def _choose(self, selected):
        for key, box in self.groups.items():
            box.setChecked(key in selected)

    @staticmethod
    def _checked(boxes):
        return {key for key, box in boxes.items() if box.isChecked()}

    def fields(self) -> set[str]:
        return appearance_fields(self._checked(self.groups), self._checked(self.subjects), self._checked(self.scripts))

    def _sync_footer(self, *_args):
        super()._sync_footer()
        if not hasattr(self, "scripts"):  # The base dialog sets up its selection first.
            return
        by_script = bool(SCRIPT_GROUPS & self._checked(self.groups))
        for box in self.scripts.values():
            box.setEnabled(by_script)
        if not self.fields():
            self.ok_button.setEnabled(False)
