"""Export location, preview, and progress presentation components."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import Optional, Sequence

from PyQt6.QtCore import QSize, Qt, pyqtSignal as Signal
from PyQt6.QtGui import QColor, QImage, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox as FluentComboBox,
    FluentIcon as FIF,
    LineEdit as FluentLineEdit,
    PrimaryPushButton as FluentPrimaryPushButton,
    ProgressBar as FluentProgressBar,
    PushButton as FluentPushButton,
    RadioButton as FluentRadioButton,
    ScrollArea,
    SimpleCardWidget,
    SpinBox as FluentSpinBox,
    DoubleSpinBox as FluentDoubleSpinBox,
    StrongBodyLabel,
    ToolButton as FluentToolButton,
)

from krok_helper.localization import LocalizedText, localized_processing_message
from krok_helper.qfluent_compat import ModelessDialog, dialog_actions, dialog_layout
from krok_helper.subtitle_render.engine.export.encoder_select import (
    CODEC_H264,
    CODEC_HEVC,
    CPU_PRESET_LABELS,
    CPU_PRESETS,
    DEFAULT_CPU_PRESET,
    DEFAULT_QUALITY,
    DEFAULT_VIDEO_BITRATE_MBPS,
    ENCODER_AMF_CQP,
    ENCODER_AMF_QVBR,
    ENCODER_AUTO,
    ENCODER_CPU,
    ENCODER_MEDIAFOUNDATION,
    ENCODER_NVENC,
    ENCODER_QSV,
    ENCODER_VIDEOTOOLBOX,
    ENCODER_ADRENO_TERMUXVA,
    ENCODER_MAIL_TERMUXVA,
)
from krok_helper.subtitle_render.engine.export.render_job import (
    OUTPUT_FORMAT_MOV_QTRLE,
    OUTPUT_FORMAT_MOV_TRANSPARENT,
    OUTPUT_FORMAT_MP4,
    OUTPUT_FORMAT_PNG_COMPOSITED,
    OUTPUT_FORMAT_PNG_TRANSPARENT,
)
from krok_helper.subtitle_render.domain.models import (
    DEFAULT_EXPORT_NAME_TEMPLATE,
    EXPORT_NAME_TEMPLATE_FIELDS,
)
from krok_helper.subtitle_render.frontend.widgets.theme import (
    palette,
    stage_bg,
    themed,
)
from krok_helper.subtitle_render.frontend.preview.player_window import AspectRatioBox
from krok_helper.subtitle_render.frontend.properties.controls.inputs import NoWheelSpinBox
from krok_helper.subtitle_render.frontend.widgets.canvas_preset import (
    CanvasSizePresetController,
)
from krok_helper.subtitle_render.frontend.workflow.ui_text import WorkflowLanguageMixin, add_choice, bind, caption, t

EXPORT_DIR_SOURCE_VIDEO = "source_video"
EXPORT_DIR_CUSTOM = "custom"
EXPORT_PREVIEW_DEFAULT_WIDTH = 640
EXPORT_PREVIEW_MIN_WIDTH = 320

EXPORT_FORMAT_CHOICES: tuple[tuple[str, str], ...] = (
    (OUTPUT_FORMAT_MP4, "MP4 视频"),
    (OUTPUT_FORMAT_PNG_TRANSPARENT, "PNG 序列（透明字幕）"),
    (OUTPUT_FORMAT_PNG_COMPOSITED, "PNG 序列（含背景）"),
    (OUTPUT_FORMAT_MOV_TRANSPARENT, "透明视频 ProRes 4444"),
    (OUTPUT_FORMAT_MOV_QTRLE, "透明视频 QuickTime 动画"),
)
"""(output_format, 显示名) 供导出页「输出格式」下拉与状态栏文案共用。"""

EXPORT_FORMAT_SUFFIX_LABELS = {
    OUTPUT_FORMAT_MP4: ".mp4",
    OUTPUT_FORMAT_MOV_TRANSPARENT: ".mov",
    OUTPUT_FORMAT_MOV_QTRLE: ".mov",
    OUTPUT_FORMAT_PNG_TRANSPARENT: "\\ PNG 序列文件夹",
    OUTPUT_FORMAT_PNG_COMPOSITED: "\\ PNG 序列文件夹",
}
"""导出文件名输入框后缀徽标文案（PNG 序列以导出名建子文件夹）。"""


def _accent_tint(p, light: float, dark: float) -> str:
    color = QColor(p.accent_primary)
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {dark if p.is_dark else light})"


def make_card_icon_badge(icon: FIF) -> QLabel:
    """Build the themed icon badge shared by export cards."""
    badge = QLabel()
    badge.setObjectName("SrExportCardBadge")
    badge.setFixedSize(26, 26)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def _qss() -> str:
        # themed() 主题切换时重跑 factory，顺带把 pixmap 换成当前品牌色
        p = palette()
        badge.setPixmap(
            icon.icon(color=QColor(p.accent_primary)).pixmap(QSize(14, 14))
        )
        tint = _accent_tint(p, 0.12, 0.18)
        return f"#SrExportCardBadge {{ background: {tint}; border-radius: 8px; }}"

    themed(badge, _qss)
    return badge


def make_export_card(
    title_text: str,
    theme_labels: list[QWidget],
    header_action: Optional[QWidget] = None,
    icon: Optional[FIF] = None,
) -> tuple[SimpleCardWidget, QVBoxLayout]:
    """Build one export settings card while retaining themed labels."""
    card = SimpleCardWidget()
    layout = QVBoxLayout(card)
    layout.setContentsMargins(20, 14, 20, 16)
    layout.setSpacing(10)
    header = caption(StrongBodyLabel(title_text))
    theme_labels.append(header)
    header_row = QHBoxLayout()
    header_row.setContentsMargins(0, 0, 0, 0)
    header_row.setSpacing(8)
    if icon is not None:
        header_row.addWidget(
            make_card_icon_badge(icon),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
    header_row.addWidget(header)
    header_row.addStretch(1)
    if header_action is not None:
        header_row.addWidget(header_action, 0, Qt.AlignmentFlag.AlignVCenter)
    layout.addLayout(header_row)
    return card, layout


def make_export_spin(
    minimum: int,
    maximum: int,
    value: int,
    suffix: str,
) -> FluentSpinBox:
    """Build an export numeric field with the established dimensions.

    The wheel scrolls the page instead of changing the value.
    """
    spin = NoWheelSpinBox()
    spin.setRange(minimum, maximum)
    spin.setValue(value)
    spin.setSuffix(suffix)
    spin.setMinimumHeight(32)
    return spin


class QualitySpinBox(FluentDoubleSpinBox):
    """Shared quality value in 0.5 steps; whole values show without ``.0``."""

    def __init__(self, value: float) -> None:
        super().__init__()
        self.setDecimals(1)
        self.setRange(0, 51)
        self.setSingleStep(0.5)
        self.setValue(value)
        self.setMinimumHeight(32)

    def textFromValue(self, value: float) -> str:  # noqa: N802
        return f"{round(value, 1):g}"

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        # Scrolling the export page must not change the quality value.
        event.ignore()


class ExportSizeEdit(FluentLineEdit):
    """导出宽/高的纯输入框，保留 SpinBox 兼容的 value/setValue/valueChanged 面。

    不带步进按钮与上下箭头，窄空间下只占文字所需宽度；提交语义与原
    SpinBox 关闭键盘跟踪后一致——回车或失焦才生效，失焦时无法完整
    解析的半成品文本回退为已提交值。
    """

    valueChanged = Signal(int)

    def __init__(self, minimum: int, maximum: int, value: int) -> None:
        super().__init__()
        self._minimum = minimum
        self._maximum = maximum
        self._value = max(minimum, min(maximum, int(value)))
        self.setMinimumHeight(32)
        self.setText(str(self._value))
        self.editingFinished.connect(self._commit_editing)

    def setRange(self, minimum: int, maximum: int) -> None:
        self._minimum = minimum
        self._maximum = maximum
        self.setValue(self._value)

    def value(self) -> int:
        return self._value

    def setValue(self, value: int) -> None:
        clamped = max(self._minimum, min(self._maximum, int(value)))
        changed = clamped != self._value
        self._value = clamped
        if self.text().strip() != str(clamped):
            self.setText(str(clamped))
        if changed:
            self.valueChanged.emit(clamped)

    def _commit_editing(self) -> None:
        text = self.text().strip()
        if not text.isdigit():
            self.setText(str(self._value))
            return
        self.setValue(int(text))

    def flush_editing(self) -> None:
        """导出/保存前兜底提交完整且在范围内的文本；半成品保持原样。"""
        text = self.text().strip()
        if text.isdigit():
            parsed = int(text)
            if self._minimum <= parsed <= self._maximum:
                self.setValue(parsed)


def make_labeled_export_control(
    label_text: str,
    control: QWidget,
    theme_labels: list[QWidget],
) -> QWidget:
    """Wrap an export control with its retained semantic caption."""
    box = QWidget()
    # 工作台全局 QSS 会给裸 QWidget 刷底色，在白色卡片里会显出灰块
    box.setObjectName("SrExportFieldBox")
    themed(box, lambda: "#SrExportFieldBox { background: transparent; }")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    label = caption(CaptionLabel(label_text))
    theme_labels.append(label)
    layout.addWidget(label)
    layout.addWidget(control)
    return box


def sync_export_preset_enabled(encoder_combo, preset_combo) -> None:
    """Apply the existing CPU-preset availability rule to export controls."""
    mode = str(encoder_combo.currentData() or ENCODER_CPU)
    cpu_possible = mode in (ENCODER_CPU, ENCODER_AUTO)
    preset_combo.setEnabled(cpu_possible)
    bind(preset_combo.setToolTip,
        "" if cpu_possible else "CPU preset 仅在 CPU / libx264 编码时生效。"
    )


class SettingsColumnScrollArea(ScrollArea):
    """竖向按内容自适应高度的滚动区。

    空间充足时 sizeHint 等于内容高度（配合 Maximum 垂直策略，保持设置列
    原有的整体垂直居中布局）；窗口高度不足时被布局压矮，出现竖向滚动条，
    控件不再被挤压或截断。
    """

    def sizeHint(self) -> QSize:
        content = self.widget()
        base = super().sizeHint()
        if content is None:
            return base
        return QSize(base.width(), content.sizeHint().height())


def nearest_existing_directory(raw: str | Path) -> str:
    """浏览对话框的起始目录：从给定路径逐级向上找第一个真实存在的目录。

    Windows 原生文件夹对话框（``getExistingDirectory``）遇到不存在的起始
    目录时，``SHCreateItemFromParsingName`` 失败、``SetFolder`` 被静默跳过，
    对话框会打开系统按进程记住的「上次访问目录」，看起来就像完全忽略了
    界面上显示的路径。自定义目录被删掉、工程换机恢复等情况都会触发；
    这里向上找最近的现存祖先目录，全都找不到时退回用户主目录。
    """
    text = str(raw).strip()
    if not text:
        return str(Path.home())
    candidate = Path(text).expanduser()
    if candidate.is_file():
        candidate = candidate.parent
    for directory in (candidate, *candidate.parents):
        if directory.is_dir():
            return str(directory)
    return str(Path.home())


class ExportLocationDialog(WorkflowLanguageMixin, ModelessDialog):
    """字幕视频导出目录与文件名偏好。"""

    def __init__(
        self,
        mode: str,
        custom_dir: str,
        initial_dir: Path,
        parent: Optional[QWidget] = None,
        name_template: str = DEFAULT_EXPORT_NAME_TEMPLATE,
    ) -> None:
        super().__init__(parent)
        bind(self.setWindowTitle, "导出视频位置与命名")
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumWidth(520)
        layout = dialog_layout(self, heading=True)

        title = caption(StrongBodyLabel("导出视频位置", self))
        layout.addWidget(title)
        self.source_radio = caption(FluentRadioButton("保存在字幕视频所在目录", self))
        self.custom_radio = caption(FluentRadioButton("保存在指定目录", self))
        group = QButtonGroup(self)
        group.addButton(self.source_radio)
        group.addButton(self.custom_radio)
        layout.addWidget(self.source_radio)
        layout.addWidget(self.custom_radio)

        directory_row = QHBoxLayout()
        directory_row.setContentsMargins(24, 0, 0, 0)
        directory_row.setSpacing(8)
        self.directory_edit = FluentLineEdit(self)
        self.directory_edit.setReadOnly(True)
        bind(self.directory_edit.setPlaceholderText, "选择指定目录")
        self.directory_edit.setText(custom_dir)
        self.browse_button = caption(FluentPushButton(FIF.FOLDER, "浏览", self))
        directory_row.addWidget(self.directory_edit, 1)
        directory_row.addWidget(self.browse_button)
        layout.addLayout(directory_row)

        hint = caption(CaptionLabel(
            "没有视频素材时，将使用背景素材或字幕文件所在目录。",
            self,
        ))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        layout.addSpacing(6)
        layout.addWidget(caption(StrongBodyLabel("默认文件名", self)))
        self.name_template_edit = FluentLineEdit(self)
        self.name_template_edit.setPlaceholderText(DEFAULT_EXPORT_NAME_TEMPLATE)
        self.name_template_edit.setText(name_template)
        layout.addWidget(self.name_template_edit)

        self.name_hint = CaptionLabel(self)
        self.name_hint.setWordWrap(True)
        self._refresh_name_hint()
        layout.addWidget(self.name_hint)
        self.name_error_label = CaptionLabel("", self)
        self.name_error_label.setWordWrap(True)
        self.name_error_label.setVisible(False)
        layout.addWidget(self.name_error_label)
        self.name_template_edit.textChanged.connect(self._sync_controls)

        cancel_button = caption(FluentPushButton("取消", self))
        self.ok_button = caption(FluentPrimaryPushButton("确定", self))
        cancel_button.clicked.connect(self.reject)
        self.ok_button.clicked.connect(self.accept)
        layout.addLayout(dialog_actions(self.ok_button, cancel_button))

        self._initial_dir = initial_dir
        self.source_radio.setChecked(mode != EXPORT_DIR_CUSTOM)
        self.custom_radio.setChecked(mode == EXPORT_DIR_CUSTOM)
        self.source_radio.toggled.connect(self._sync_controls)
        self.custom_radio.toggled.connect(self._sync_controls)
        self.browse_button.clicked.connect(self._browse)
        self._sync_controls()

    def _refresh_name_hint(self) -> None:
        fields = t("；").join(
            f"{{{name}}} {t(description)}" for name, description in EXPORT_NAME_TEMPLATE_FIELDS.items()
        )
        self.name_hint.setText(t(
            "可用占位符：{fields}。不用写 .mp4。\n留空则用默认：{default}。改动只影响之后新载入的素材，不会改掉你已经手填的文件名。",
            fields=fields, default=DEFAULT_EXPORT_NAME_TEMPLATE,
        ))

    def retranslate_ui(self) -> None:
        super().retranslate_ui()
        if hasattr(self, "name_hint"):
            self._refresh_name_hint()

    def _browse(self) -> None:
        start = nearest_existing_directory(
            self.directory_edit.text().strip() or str(self._initial_dir)
        )
        selected = QFileDialog.getExistingDirectory(
            self, t("选择字幕视频导出目录"), start
        )
        if selected:
            self.directory_edit.setText(selected)
            self.custom_radio.setChecked(True)
            self._sync_controls()

    def _name_template_error(self) -> str:
        """模板不合法时的原因；空串表示可用。留空视为用默认。"""
        from krok_helper.errors import ProcessingError
        from krok_helper.pipeline import validate_output_name_template

        template = self.name_template_edit.text().strip()
        if not template:
            return ""
        try:
            validate_output_name_template(
                template, t("导出文件名"), set(EXPORT_NAME_TEMPLATE_FIELDS)
            )
        except ProcessingError as exc:
            return localized_processing_message(exc)
        return ""

    def _sync_controls(self) -> None:
        custom = self.custom_radio.isChecked()
        self.directory_edit.setEnabled(custom)
        self.browse_button.setEnabled(custom)
        # 模板写错就在这里拦住，别等到点了导出才报错。
        error = self._name_template_error()
        self.name_error_label.setText(error)
        self.name_error_label.setVisible(bool(error))
        self.ok_button.setEnabled(
            (not custom or bool(self.directory_edit.text().strip())) and not error
        )

    def selection(self) -> tuple[str, str]:
        mode = EXPORT_DIR_CUSTOM if self.custom_radio.isChecked() else EXPORT_DIR_SOURCE_VIDEO
        return mode, self.directory_edit.text().strip()

    def name_template(self) -> str:
        return self.name_template_edit.text().strip() or DEFAULT_EXPORT_NAME_TEMPLATE


def export_preview_width(
    view_size: QSize,
    device_pixel_ratio: float,
    output_width: int,
    output_height: int,
) -> int:
    """Return the fitted preview width in physical pixels."""
    safe_output_width = max(int(output_width), 1)
    fallback = min(safe_output_width, EXPORT_PREVIEW_DEFAULT_WIDTH)
    if (
        view_size.width() <= 0
        or view_size.height() <= 0
        or output_width <= 0
        or output_height <= 0
        or not isfinite(device_pixel_ratio)
        or device_pixel_ratio <= 0
    ):
        return fallback
    fitted_logical_width = min(
        float(view_size.width()),
        float(view_size.height()) * output_width / output_height,
    )
    physical_width = int(round(fitted_logical_width * device_pixel_ratio))
    return min(safe_output_width, max(EXPORT_PREVIEW_MIN_WIDTH, physical_width))


def physical_preview_size(size: QSize, device_pixel_ratio: float) -> QSize:
    """Convert a logical widget size to a positive physical-pixel size."""
    dpr = device_pixel_ratio if isfinite(device_pixel_ratio) and device_pixel_ratio > 0 else 1.0
    return QSize(
        max(int(round(size.width() * dpr)), 1),
        max(int(round(size.height() * dpr)), 1),
    )


def scaled_preview_pixmap(
    frame: QPixmap,
    logical_size: QSize,
    device_pixel_ratio: float,
) -> QPixmap:
    """Scale a frame for a logical widget while retaining physical pixels."""
    dpr = device_pixel_ratio if isfinite(device_pixel_ratio) and device_pixel_ratio > 0 else 1.0
    target_size = physical_preview_size(logical_size, dpr)
    pixmap = frame.scaled(
        target_size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    if pixmap.size() != target_size:
        pixmap = pixmap.copy(
            max((pixmap.width() - target_size.width()) // 2, 0),
            max((pixmap.height() - target_size.height()) // 2, 0),
            target_size.width(),
            target_size.height(),
        )
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


class ExportMonitorView(WorkflowLanguageMixin, QLabel):
    """导出预览画面（仿 N3 出力预览）：保持纵横比缩放显示最近合成帧。

    无帧时显示占位文案；有帧后 resize 会用原图重新缩放，避免累积模糊。
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._frame: Optional[QPixmap] = None
        self.setMinimumSize(1, 1)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        themed(
            self,
            lambda: (
                f"background: {stage_bg()}; border-radius: 8px;"
                f" color: {palette().text_hint}; font-size: 10pt;"
            ),
        )
        self.clear_frame()

    def set_frame(self, image: QImage) -> None:
        self._frame = QPixmap.fromImage(image)
        self.setText("")
        self._rescale()

    def clear_frame(self) -> None:
        self._frame = None
        self.setPixmap(QPixmap())
        self.setText(t("准备开始导出"))

    def retranslate_ui(self) -> None:
        if getattr(self, "_frame", None) is None:
            self.setText(t("准备开始导出"))

    def _rescale(self) -> None:
        if self._frame is None or self._frame.isNull():
            return
        self.setPixmap(
            scaled_preview_pixmap(
                self._frame,
                self.size(),
                float(self.devicePixelRatioF()),
            )
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._rescale()


class ExportMonitorFrame(AspectRatioBox):
    """Top-align the image and report width changes for fitting its card."""

    widthChanged = Signal()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.widthChanged.emit()

    def _update_child_geometry(self) -> None:
        super()._update_child_geometry()
        self._child.move(self._child.x(), 0)


@dataclass(frozen=True)
class ExportWorkspaceControls:
    """Explicit widget contract consumed by the application coordinator."""

    theme_labels: list[QWidget]
    settings_col: QWidget
    location_settings_button: FluentToolButton
    directory_edit: FluentLineEdit
    browse_button: FluentPushButton
    name_edit: FluentLineEdit
    format_combo: FluentComboBox
    name_suffix_label: QLabel
    size_preset_combo: FluentComboBox
    size_preset_controller: CanvasSizePresetController
    width_spin: ExportSizeEdit
    height_spin: ExportSizeEdit
    fps_combo: FluentComboBox
    fps_spin: FluentDoubleSpinBox
    encoder_combo: FluentComboBox
    encoder_hint_label: QLabel
    codec_combo: FluentComboBox
    preset_combo: FluentComboBox
    crf_spin: FluentDoubleSpinBox
    bitrate_spin: FluentSpinBox
    encoding_parallelism_spin: FluentSpinBox
    quality_label: CaptionLabel
    gpu_preview_check: CheckBox
    gpu_export_check: CheckBox
    rgb_composite_check: CheckBox
    low_priority_check: CheckBox
    monitor_card: SimpleCardWidget
    monitor_layout: QVBoxLayout
    eta_label: CaptionLabel
    monitor_header: QHBoxLayout
    monitor_view: ExportMonitorView
    monitor_frame: AspectRatioBox
    format_label: CaptionLabel
    progress: FluentProgressBar
    status_label: CaptionLabel
    start_button: FluentPrimaryPushButton
    clip_button: FluentPushButton
    benchmark_button: FluentPushButton
    stop_button: FluentPushButton


def sync_export_quality_controls(controls: ExportWorkspaceControls, encoder_mode: str) -> None:
    """Show the encoder's input while retaining both independent values."""
    uses_bitrate = encoder_mode in (
        ENCODER_VIDEOTOOLBOX,
        ENCODER_ADRENO_TERMUXVA,
        ENCODER_MAIL_TERMUXVA,
    )
    bind(controls.quality_label.setText, "平均码率（Mbps）" if uses_bitrate else "质量值")
    controls.crf_spin.setVisible(not uses_bitrate)
    controls.bitrate_spin.setVisible(uses_bitrate)
    supported = encoder_mode in {ENCODER_CPU, ENCODER_NVENC, ENCODER_QSV}
    controls.encoding_parallelism_spin.setEnabled(supported)
    bind(controls.encoding_parallelism_spin.setToolTip,
         "0 为自动；CPU 软编使用编码线程数，NVENC 使用并发帧表面数，QSV 使用异步深度。"
         if supported else "当前编码器不使用这个数值，按自身默认设置运行；切回 CPU、NVENC 或 QSV 时仍可使用已选数值。")


class ExportWorkspaceView(WorkflowLanguageMixin, QWidget):
    """Own the export workspace widgets and report user intent via signals."""

    locationSettingsRequested = Signal()
    directoryEditingFinished = Signal()
    browseRequested = Signal()
    encoderChanged = Signal()
    codecChanged = Signal()
    formatChanged = Signal()
    startRequested = Signal()
    clipRequested = Signal()
    benchmarkRequested = Signal()
    stopRequested = Signal()

    def __init__(
        self,
        *,
        fps_options: Sequence[int],
        gpu_preview_checked: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SubtitleExportPage")
        themed(
            self,
            lambda: "#SubtitleExportPage { background: transparent; }",
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 4, 24, 16)
        outer.setSpacing(10)

        # 内容列限制最大宽度并水平居中，宽屏下表单不再拉满整行。
        column = QWidget(self)
        column.setObjectName("SrExportColumn")
        themed(column, lambda: "#SrExportColumn { background: transparent; }")
        column.setMaximumWidth(1200)
        column.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        center_row = QHBoxLayout()
        center_row.setContentsMargins(0, 0, 0, 0)
        center_row.addStretch(1)
        center_row.addWidget(column)
        center_row.addStretch(1)
        outer.addLayout(center_row, 1)

        # qfluentwidgets 语义标签自行跟随主题；保留实例引用，防止被 GC 移出
        # styleSheetManager 的 WeakKeyDictionary 后主题失效（同 SUG 导出页的教训）。
        theme_labels: list[QWidget] = []
        body_row = QHBoxLayout()
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(16)
        settings_col = QWidget()
        settings_col.setObjectName("SrExportSettingsCol")
        themed(
            settings_col,
            lambda: "#SrExportSettingsCol { background: transparent; }",
        )
        # 竖向滚动兜底：低分屏 / 高缩放下内容超出可视高度时滚动而不是互相挤压。
        settings_col.setMinimumWidth(400)
        settings_scroll = SettingsColumnScrollArea()
        settings_scroll.setObjectName("SrExportSettingsScroll")
        themed(
            settings_scroll,
            lambda: "#SrExportSettingsScroll { background: transparent; border: none; }",
        )
        settings_scroll.setWidget(settings_col)
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        settings_scroll.setFixedWidth(430)
        settings_scroll.setSizePolicy(
            QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Maximum,
        )
        settings_layout = QVBoxLayout(settings_col)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        settings_layout.setSpacing(12)

        location_settings_button = FluentToolButton(FIF.SETTING)
        bind(location_settings_button.setToolTip, "导出视频位置与默认文件名设置")
        location_settings_button.setFixedSize(30, 30)
        location_settings_button.setIconSize(QSize(16, 16))
        location_settings_button.clicked.connect(
            lambda _checked=False: self.locationSettingsRequested.emit()
        )
        output_card, output_layout = make_export_card(
            "输出文件",
            theme_labels,
            location_settings_button,
            icon=FIF.SAVE_AS,
        )
        dir_row = QHBoxLayout()
        dir_row.setContentsMargins(0, 0, 0, 0)
        dir_row.setSpacing(8)
        directory_edit = FluentLineEdit()
        bind(directory_edit.setPlaceholderText, "选择输出文件夹")
        directory_edit.editingFinished.connect(self.directoryEditingFinished.emit)
        browse_button = caption(FluentPushButton(FIF.FOLDER, "浏览"))
        browse_button.clicked.connect(
            lambda _checked=False: self.browseRequested.emit()
        )
        dir_row.addWidget(directory_edit, 1)
        dir_row.addWidget(browse_button)
        output_layout.addLayout(dir_row)

        # 输出格式独占一行：与文件名同行会严重挤压文件名输入框。
        format_row = QHBoxLayout()
        format_row.setContentsMargins(0, 0, 0, 0)
        format_row.setSpacing(8)
        format_combo = FluentComboBox()
        format_combo.setMinimumHeight(32)
        for format_value, format_text in EXPORT_FORMAT_CHOICES:
            add_choice(format_combo, format_text, userData=format_value)
        bind(format_combo.setToolTip, "PNG 序列输出到以导出名命名的独立子文件夹（名称_000001.png 起）；<br>"
            "透明视频两种编码均带 alpha 通道：ProRes 4444 体积大但剪辑软件兼容性最好（推荐），<br>"
            "QuickTime 动画无损且体积小——注意多数播放器不合成透明视频的 alpha（显示为黑底），<br>"
            "属正常现象，导入剪辑软件即为透明。")
        format_combo.currentIndexChanged.connect(
            lambda _index: self.formatChanged.emit()
        )
        format_row.addWidget(
            make_labeled_export_control("输出格式", format_combo, theme_labels)
        )
        output_layout.addLayout(format_row)

        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(8)
        name_edit = FluentLineEdit()
        bind(name_edit.setPlaceholderText, "文件名（默认：视频文件名_yurika出力）")
        name_suffix = QLabel(".mp4")
        name_suffix.setObjectName("SrExportExtBadge")
        themed(
            name_suffix,
            lambda: (
                "#SrExportExtBadge {{ color: {fg}; background: {bg};"
                " border-radius: 6px; padding: 4px 8px;"
                " font-size: 9pt; font-weight: 600; }}"
            ).format(
                fg=palette().accent_primary,
                bg=_accent_tint(palette(), 0.10, 0.16),
            ),
        )
        name_row.addWidget(name_edit, 1)
        name_row.addWidget(name_suffix)
        output_layout.addLayout(name_row)
        settings_layout.addWidget(output_card)

        params_card, params_layout = make_export_card(
            "画面与编码",
            theme_labels,
            icon=FIF.VIDEO,
        )
        sync_hint = caption(QLabel("宽度 / 高度 / 帧率与预览页的「画面」设置双向联动。"))
        sync_hint.setObjectName("SrExportSyncHint")
        sync_hint.setWordWrap(True)
        themed(
            sync_hint,
            lambda: (
                "#SrExportSyncHint {{ background: {bg}; color: {fg};"
                " border-radius: 6px; padding: 6px 10px; font-size: 9pt; }}"
            ).format(
                bg="#26313F" if palette().is_dark else "#EEF4FF",
                fg="#A6C8FF" if palette().is_dark else "#3D6BBF",
            ),
        )
        params_layout.addWidget(sync_hint)

        params_row = QHBoxLayout()
        params_row.setContentsMargins(0, 0, 0, 0)
        params_row.setSpacing(8)
        width_spin = ExportSizeEdit(160, 7680, 1920)
        height_spin = ExportSizeEdit(90, 4320, 1080)
        size_preset_combo = FluentComboBox()
        size_preset_combo.setMinimumHeight(32)
        size_preset_controller = CanvasSizePresetController(
            size_preset_combo, width_spin, height_spin, source_modes=True
        )
        fps_combo = FluentComboBox()
        fps_combo.setMinimumHeight(32)
        add_choice(fps_combo, "跟随原视频", userData="source")
        add_choice(fps_combo, "原视频 2×", userData="source_2x")
        for fps in fps_options:
            fps_combo.addItem(f"{fps} fps", userData=fps)
        add_choice(fps_combo, "自定义", userData="custom")
        fps_combo.setCurrentIndex(fps_combo.findData(60))
        fps_spin = FluentDoubleSpinBox()
        fps_spin.setRange(0.01, 1000)
        fps_spin.setDecimals(2)
        fps_spin.setValue(60)
        fps_spin.setSuffix(" fps")
        fps_spin.setKeyboardTracking(False)
        fps_spin.setMinimumHeight(32)
        bind(fps_combo.setToolTip, "2× 按原视频帧率计算；背景复制帧，字幕按输出帧率渲染。")
        # 常用格式与宽高同行；输入框保持窄宽度，由下拉项短文案控制整体宽度。
        params_row.addWidget(
            make_labeled_export_control("分辨率", size_preset_combo, theme_labels)
        )
        params_row.addWidget(
            make_labeled_export_control("宽度", width_spin, theme_labels), 1
        )
        params_row.addWidget(
            make_labeled_export_control("高度", height_spin, theme_labels), 1
        )
        params_layout.addLayout(params_row)
        fps_row = QHBoxLayout()
        fps_row.setSpacing(8)
        fps_row.addWidget(make_labeled_export_control("帧率", fps_combo, theme_labels), 1)
        fps_row.addWidget(make_labeled_export_control("自定义 / 当前值", fps_spin, theme_labels), 1)
        params_layout.addLayout(fps_row)

        encode_row = QHBoxLayout()
        encode_row.setContentsMargins(0, 0, 0, 0)
        encode_row.setSpacing(10)
        encoder_combo = FluentComboBox()
        encoder_combo.setMinimumHeight(32)
        add_choice(encoder_combo, "CPU 软编", userData=ENCODER_CPU)
        add_choice(encoder_combo, "自动硬编", userData=ENCODER_AUTO)
        encoder_combo.addItem("Apple VideoToolbox", userData=ENCODER_VIDEOTOOLBOX)
        encoder_combo.addItem("NVIDIA NVENC", userData=ENCODER_NVENC)
        encoder_combo.addItem("Intel QSV", userData=ENCODER_QSV)
        encoder_combo.addItem("AMD AMF (QVBR)", userData=ENCODER_AMF_QVBR)
        encoder_combo.addItem("AMD AMF (CQP)", userData=ENCODER_AMF_CQP)
        add_choice(encoder_combo, "骁龙 Media Foundation", userData=ENCODER_MEDIAFOUNDATION)
        add_choice(encoder_combo, "骁龙TermuxVA", userData=ENCODER_ADRENO_TERMUXVA)
        add_choice(encoder_combo, "其他TermuxVA", userData=ENCODER_MAIL_TERMUXVA)
        bind(encoder_combo.setToolTip, "AMD 显卡的两个档位：QVBR 把质量值换算成质量等级，体积更可控；<br>"
            "CQP 与 NicoKaraMaker3 相同，质量值直接作为固定量化参数，<br>"
            "画质上限更高，但数值越小文件越大，0 接近无损、体积会非常大。<br>"
            "TermuxVA 两个档位仅限 安卓termux+任意容器linux+termux:X11前端。<br>"
            "需在宿主端提前安装运行termux-va进程，高通可选用骁龙，天玑等mali gpu可尝试其他")
        encoder_combo.currentIndexChanged.connect(
            lambda _index: self.encoderChanged.emit()
        )
        codec_combo = FluentComboBox()
        codec_combo.setMinimumHeight(32)
        codec_combo.addItem("H.264 (AVC)", userData=CODEC_H264)
        codec_combo.addItem("H.265 (HEVC)", userData=CODEC_HEVC)
        bind(codec_combo.setToolTip, "H.265 同画质体积更小，但编码更慢、老设备兼容性略差。")
        codec_combo.currentIndexChanged.connect(
            lambda _index: self.codecChanged.emit()
        )
        encode_row.addWidget(
            make_labeled_export_control("编码器", encoder_combo, theme_labels)
        )
        encode_row.addWidget(
            make_labeled_export_control("视频编码", codec_combo, theme_labels)
        )
        params_layout.addLayout(encode_row)

        # Shown only when a trial encode found the selected hardware encoder unusable.
        encoder_hint_label = QLabel("")
        encoder_hint_label.setObjectName("SrExportEncoderHint")
        encoder_hint_label.setWordWrap(True)
        themed(
            encoder_hint_label,
            lambda: (
                "#SrExportEncoderHint {{ background: {bg}; color: {fg};"
                " border-radius: 6px; padding: 6px 10px; font-size: 9pt; }}"
            ).format(
                bg="#3A2E1C" if palette().is_dark else "#FFF4E5",
                fg="#FFC772" if palette().is_dark else "#9A5B00",
            ),
        )
        encoder_hint_label.hide()
        params_layout.addWidget(encoder_hint_label)

        quality_row = QHBoxLayout()
        quality_row.setContentsMargins(0, 0, 0, 0)
        quality_row.setSpacing(10)
        preset_combo = FluentComboBox()
        preset_combo.setMinimumHeight(32)
        for preset in CPU_PRESETS:
            if preset in CPU_PRESET_LABELS:
                add_choice(preset_combo, CPU_PRESET_LABELS[preset], userData=preset)
            else:
                preset_combo.addItem(preset, userData=preset)
        preset_combo.setCurrentIndex(max(preset_combo.findData(DEFAULT_CPU_PRESET), 0))
        crf_spin = QualitySpinBox(DEFAULT_QUALITY)
        bind(crf_spin.setToolTip, "统一质量值：数值越小画质越高、文件越大；CPU 编码时，18 通常接近视觉无损。<br>"
            "NVIDIA NVENC 会在后台加 5.5，使画质与 CPU 编码大致相当；<br>"
            "AMD AMF (QVBR) 会在后台换算为对应质量等级，AMD AMF (CQP) 则直接作为固定量化参数直通；<br>"
            "骁龙 Media Foundation 会在后台换算为 0-100 的质量等级；<br>"
            "实际画质和文件大小会因显卡型号、编码器与画面内容而异。")
        bitrate_spin = make_export_spin(1, 2000, DEFAULT_VIDEO_BITRATE_MBPS, "")
        bitrate_spin.hide()
        quality_row.addWidget(
            make_labeled_export_control("CPU preset", preset_combo, theme_labels)
        )
        quality_box = make_labeled_export_control("质量值", crf_spin, theme_labels)
        quality_label = quality_box.findChild(CaptionLabel)
        quality_box.layout().addWidget(bitrate_spin)
        quality_row.addWidget(quality_box)
        params_layout.addLayout(quality_row)

        encoding_parallelism_spin = make_export_spin(0, 64, 0, "")
        bind(encoding_parallelism_spin.setSpecialValueText, "自动")
        params_layout.addWidget(
            make_labeled_export_control("编码并行度", encoding_parallelism_spin, theme_labels)
        )

        settings_layout.addWidget(params_card)

        # 显式 parent 防止可见 CheckBox 在加入布局前短暂成为顶层窗口。
        gpu_preview_check = caption(CheckBox("使用 GPU 渲染字幕预览", settings_col))
        gpu_preview_check.setChecked(gpu_preview_checked)
        bind(gpu_preview_check.setToolTip, "开启后使用 GPU 渲染字幕预览，关闭后使用 CPU（Skia Raster）。")
        gpu_export_check = caption(CheckBox("使用 GPU 渲染字幕导出", settings_col))
        gpu_export_check.setChecked(True)
        bind(gpu_export_check.setToolTip, "仅控制字幕渲染。视频仍由所选编码器输出。")
        rgb_composite_check = caption(CheckBox("MP4 在 RGB 下合成字幕（较慢）", settings_col))
        bind(rgb_composite_check.setToolTip,
             "默认直接在 YUV 4:2:0 下合成字幕，导出更快。开启后改为先在 RGB 下合成再转换（旧版做法），"
             "彩色细描边的边缘略好，但 MP4 本身仍是 4:2:0，差别通常难以察觉。只影响 MP4。")
        settings_layout.addWidget(gpu_preview_check)
        settings_layout.addWidget(gpu_export_check)
        low_priority_check = caption(CheckBox("低优先级导出（电脑更流畅，导出更慢）", settings_col))
        bind(low_priority_check.setToolTip,
             "导出时把字幕渲染和视频编码降为低于正常的优先级，让其他程序保持流畅，"
             "但导出通常会慢很多（实测约慢一倍）。电脑配置较低、导出时卡得无法操作时再开启。")
        settings_layout.addWidget(rgb_composite_check)
        settings_layout.addWidget(low_priority_check)
        settings_layout.addStretch(1)

        monitor_card = SimpleCardWidget()
        monitor_layout = QVBoxLayout(monitor_card)
        monitor_layout.setContentsMargins(20, 14, 20, 16)
        monitor_layout.setSpacing(10)
        monitor_header = QHBoxLayout()
        monitor_header.setContentsMargins(0, 0, 0, 0)
        monitor_title = caption(StrongBodyLabel("导出预览"))
        theme_labels.append(monitor_title)
        eta_label = CaptionLabel("")
        monitor_header.setSpacing(8)
        monitor_header.addWidget(
            make_card_icon_badge(FIF.MOVIE),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        monitor_header.addWidget(monitor_title)
        monitor_header.addStretch(1)
        monitor_header.addWidget(eta_label)
        monitor_layout.addLayout(monitor_header)
        monitor_view = ExportMonitorView()
        monitor_frame = ExportMonitorFrame(
            monitor_view,
            aspect_ratio=width_spin.value() / height_spin.value(),
        )
        monitor_frame.setMinimumSize(240, 135)
        monitor_layout.addWidget(monitor_frame, 1)
        format_label = CaptionLabel(t("输出格式: MP4 · H.264 (AVC)"))
        monitor_layout.addWidget(format_label)

        body_row.addWidget(settings_scroll, 0, Qt.AlignmentFlag.AlignTop)
        body_row.addWidget(monitor_card, 0, Qt.AlignmentFlag.AlignTop)
        body_row.addStretch(1)
        layout.addStretch(1)
        layout.addLayout(body_row)
        layout.addStretch(1)

        progress = FluentProgressBar()
        # 导出会逐帧高频上报；Fluent 的 150ms 插值动画每次 setValue() 都会
        # 重新开始，导致画面进度长期落后于已经接近完成的帧数。
        progress.setUseAni(False)
        progress.setRange(0, 1)
        progress.setValue(0)
        layout.addWidget(progress)

        status_label = CaptionLabel("")
        status_label.setWordWrap(True)
        status_label.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        layout.addWidget(status_label)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(8)
        start_button = caption(FluentPrimaryPushButton(FIF.PLAY, "开始导出"))
        start_button.setMinimumHeight(38)
        start_button.clicked.connect(
            lambda _checked=False: self.startRequested.emit()
        )
        stop_button = caption(FluentPushButton(FIF.CLOSE, "停止导出"))
        stop_button.setMinimumHeight(38)
        stop_button.setEnabled(False)
        stop_button.clicked.connect(
            lambda _checked=False: self.stopRequested.emit()
        )
        action_row.addWidget(start_button, 1)
        clip_button = caption(FluentPushButton(FIF.CUT, "导出片段…"))
        clip_button.setMinimumHeight(38)
        clip_button.clicked.connect(lambda _checked=False: self.clipRequested.emit())
        action_row.addWidget(clip_button)
        benchmark_button = caption(FluentPushButton(FIF.SPEED_HIGH, "测出最佳渲染线程数，优化后续导出…"))
        benchmark_button.setMinimumHeight(38)
        benchmark_button.clicked.connect(lambda _checked=False: self.benchmarkRequested.emit())
        bind(benchmark_button.setToolTip, "用当前工程和导出设置测试相同歌词片段，结果保存在本机。测速可能需要数分钟。")
        action_row.addWidget(benchmark_button)
        action_row.addWidget(stop_button)
        layout.addLayout(action_row)

        self.controls = ExportWorkspaceControls(
            theme_labels=theme_labels,
            settings_col=settings_col,
            location_settings_button=location_settings_button,
            directory_edit=directory_edit,
            browse_button=browse_button,
            name_edit=name_edit,
            format_combo=format_combo,
            name_suffix_label=name_suffix,
            size_preset_combo=size_preset_combo,
            size_preset_controller=size_preset_controller,
            width_spin=width_spin,
            height_spin=height_spin,
            fps_combo=fps_combo,
            fps_spin=fps_spin,
            encoder_combo=encoder_combo,
            encoder_hint_label=encoder_hint_label,
            codec_combo=codec_combo,
            preset_combo=preset_combo,
            crf_spin=crf_spin,
            bitrate_spin=bitrate_spin,
            encoding_parallelism_spin=encoding_parallelism_spin,
            quality_label=quality_label,
            gpu_preview_check=gpu_preview_check,
            gpu_export_check=gpu_export_check,
            rgb_composite_check=rgb_composite_check,
            low_priority_check=low_priority_check,
            monitor_card=monitor_card,
            monitor_layout=monitor_layout,
            eta_label=eta_label,
            monitor_header=monitor_header,
            monitor_view=monitor_view,
            monitor_frame=monitor_frame,
            format_label=format_label,
            progress=progress,
            status_label=status_label,
            start_button=start_button,
            clip_button=clip_button,
            benchmark_button=benchmark_button,
            stop_button=stop_button,
        )


def format_eta_seconds(seconds: float) -> LocalizedText:
    """导出剩余时间的短文案：1 小时 5 分 / 3 分 20 秒 / 45 秒。"""
    total = max(int(round(seconds)), 0)
    if total >= 3600:
        return LocalizedText("RenderWorkflow", "{hours} 小时 {minutes} 分", hours=total // 3600, minutes=total % 3600 // 60)
    if total >= 60:
        return LocalizedText("RenderWorkflow", "{minutes} 分 {seconds} 秒", minutes=total // 60, seconds=total % 60)
    return LocalizedText("RenderWorkflow", "{seconds} 秒", seconds=total)


def format_elapsed_seconds(seconds: float) -> LocalizedText:
    """Format a completed export duration with minutes and seconds."""
    total = max(int(round(seconds)), 0)
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return LocalizedText(
            "RenderWorkflow", "{hours} 小时 {minutes} 分 {seconds} 秒", hours=hours, minutes=minutes, seconds=seconds
        )
    return LocalizedText("RenderWorkflow", "{minutes} 分 {seconds} 秒", minutes=minutes, seconds=seconds)


def format_warning_lines(warnings: list) -> str:
    """把余白警告压成「S1 P2 T1（第 3 行）、…」式的短文案，最多点名 4 行。

    每条都带完整定位（段 / 页 / 行位 + 歌词表行号），只报行号时用户
    无法在分页排版里找到那一句。
    """
    labels = [
        localized_processing_message(warning.label()) if hasattr(warning, "label") else t("第 {number} 行", number=warning.line_index + 1)
        for warning in warnings[:4]
    ]
    text = t("、").join(labels)
    if len(warnings) > 4:
        text += t(" 等 {count} 行", count=len(warnings))
    return text


__all__ = [
    "EXPORT_DIR_CUSTOM",
    "EXPORT_DIR_SOURCE_VIDEO",
    "EXPORT_PREVIEW_DEFAULT_WIDTH",
    "EXPORT_PREVIEW_MIN_WIDTH",
    "ExportLocationDialog",
    "ExportMonitorView",
    "ExportSizeEdit",
    "ExportWorkspaceControls",
    "ExportWorkspaceView",
    "export_preview_width",
    "format_elapsed_seconds",
    "format_eta_seconds",
    "format_warning_lines",
    "make_card_icon_badge",
    "make_export_card",
    "make_export_spin",
    "make_labeled_export_control",
    "physical_preview_size",
    "scaled_preview_pixmap",
    "sync_export_preset_enabled",
    "sync_export_quality_controls",
]
