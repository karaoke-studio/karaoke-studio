"""歌词列表的逐行画面后期编辑器。"""

from krok_helper.subtitle_render.frontend.widgets.text import caption, choice
from dataclasses import replace

from PyQt6.QtWidgets import QFormLayout, QLabel, QVBoxLayout, QWidget

from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import LinePostFilterOverride, default_post_filter
from krok_helper.subtitle_render.frontend.properties.controls.inputs import WheelFocusedComboBox
from krok_helper.subtitle_render.frontend.properties.pages.post_filter_stack import PostFilterStackEditor


class LinePostFilterEditor(QWidget):
    """保留每行的继承状态；选择「本行指定」后保存这行自己的整组滤镜。"""

    def __init__(self, style: Style, value: LinePostFilterOverride | None, mixed: bool, parent=None):
        super().__init__(parent)
        self._style = style
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setSpacing(10)
        layout.addLayout(form)
        self.mode = WheelFocusedComboBox(self)
        if mixed:
            choice(self.mode, "保留各行设置", userData="keep")
        for key, label in (("inherit", "跟随全局"), ("off", "本行关闭"), ("custom", "本行指定")):
            choice(self.mode, label, userData=key)
        form.addRow(caption(QLabel("应用方式")), self.mode)

        self.stack = PostFilterStackEditor(self, style_provider=self._preview_style)
        layout.addWidget(self.stack)
        layout.addStretch(1)

        # 「本行指定」从这行已有的整组滤镜开始；没有时复制全局的叠加链，直接在其上微调。
        custom = value is not None and bool(value.filters)
        mode = "keep" if mixed else "custom" if custom else "off" if value else "inherit"
        self.mode.setCurrentIndex(self.mode.findData(mode))
        if custom:
            initial = value.filters
        elif style.post_filters:
            initial = style.post_filters
        else:
            initial = (default_post_filter(),)
        self.stack.set_filters(initial)
        self.mode.currentIndexChanged.connect(self._sync_fields)
        self._sync_fields()

    def _sync_fields(self, _index: int = 0) -> None:
        """只有自定义滤镜才展示列表与参数。"""
        self.stack.setVisible(self.mode.currentData() == "custom")
        self.stack.set_filters(self.stack.filters())

    def _preview_style(self) -> Style:
        """样片实时取弹窗中的参数，确认编辑之前不改工程样式。"""
        return replace(self._style, post_filter_enabled=True, post_filters=self.stack.filters())

    def value(self) -> LinePostFilterOverride | None:
        """使用空值跟随全局；显式关闭用空列表，也能覆盖已开启的全局滤镜。"""
        mode = self.mode.currentData()
        if mode in ("inherit", "keep"):
            return None
        if mode == "off":
            return LinePostFilterOverride()
        return LinePostFilterOverride(filters=self.stack.filters())
