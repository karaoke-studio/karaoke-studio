"""自定义图片扫字线形态（scanline_shape == "image"）契约与渲染行为。

2026-10 新增的第四种扫字线形态：用户图片（含动图 GIF/WebP）叠加在走字
锋面上，可调偏移、可关普通高亮带、可叠「取色层级」（实色上色/描边/装饰
的排列组合）；素材按绝对路径存盘、工程目录回退、缺失回退普通高亮；
不参与 utopia 缩放与布局防重叠统计。
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QRectF  # noqa: E402
from PyQt6.QtGui import QColor, QImage, QPainter  # noqa: E402

from krok_helper.subtitle_render.domain.models import (  # noqa: E402
    Style,
    normalize_scanline_image_layers,
    style_from_dict,
    style_to_dict,
    style_with_output_scanline,
)
from krok_helper.subtitle_render.domain.timing import (  # noqa: E402
    TimingChar,
    TimingLine,
    TimingTrack,
)
from krok_helper.subtitle_render.engine.value_signature import (  # noqa: E402
    lyric_layout_style_signature,
)


def _image_style(**changes) -> Style:
    base = dict(
        entry_anim="none",
        exit_anim="none",
        sync_entry=False,
        sync_ending=False,
        sync_each_page=False,
        line_lead_in_ms=0,
        line_tail_ms=200,
        scanline_enabled=True,
        scanline_width_px=18,
        scanline_color="#40E0FF",
        scanline_glow_px=6,
        scanline_shape="image",
    )
    base.update(changes)
    return Style(**base)


def _wiping_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("歌", 0),
                    TimingChar("詞", 400),
                    TimingChar("測", 800),
                ],
                end_ms=1200,
            )
        ]
    )


def _marker_png(path: Path, size: int = 24, color=(255, 60, 60, 255)) -> Path:
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle(
        [0, 0, size - 1, size - 1], fill=color
    )
    image.save(str(path))
    return path


def _marker_gif(path: Path) -> Path:
    from PIL import Image, ImageDraw

    frames = []
    for color in ((255, 40, 40, 255), (40, 255, 80, 255), (40, 120, 255, 255)):
        frame = Image.new("RGBA", (24, 24), (0, 0, 0, 0))
        ImageDraw.Draw(frame).rectangle([0, 0, 23, 23], fill=color)
        frames.append(frame)
    frames[0].save(
        str(path), save_all=True, append_images=frames[1:],
        duration=100, loop=0, disposal=2,
    )
    return path


def _visible_diff(left: bytes, right: bytes) -> int:
    import numpy as np

    a = np.frombuffer(left, dtype=np.uint8).reshape(-1, 4)
    b = np.frombuffer(right, dtype=np.uint8).reshape(-1, 4)
    return int((np.abs(a.astype(int) - b.astype(int)).max(axis=1) > 8).sum())


def _image_pixels(
    image: QImage,
    target: QColor,
    tolerance: int = 24,
    alpha_min: int = 128,
):
    """收集接近目标色的像素（含包围盒）。

    ARGB32 在内存里按小端 B,G,R,A 排布，通道下标注意别对调；
    ``alpha_min`` 用于收集发光晕这类半透明像素。
    """

    import numpy as np

    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    array = np.frombuffer(bytes(bits), dtype=np.uint8).reshape(
        image.height(), image.bytesPerLine() // 4, 4
    )[:, : image.width(), :]
    alpha = array[:, :, 3]
    blue, green, red = array[:, :, 0], array[:, :, 1], array[:, :, 2]
    mask = alpha >= alpha_min
    for channel, value in zip(
        (blue, green, red), (target.blue(), target.green(), target.red())
    ):
        mask &= np.abs(channel.astype(int) - value) <= tolerance
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return 0, None
    return len(xs), (
        int(xs.min()),
        int(ys.min()),
        int(xs.max()),
        int(ys.max()),
    )


# ---------------------------------------------------------------------------
# 模型与序列化
# ---------------------------------------------------------------------------


def test_scanline_image_style_fields_round_trip() -> None:
    style = _image_style(
        scanline_image_path="D:\\assets\\mark.webp",
        scanline_image_band_enabled=False,
        scanline_image_offset_x_px=-60,
        scanline_image_offset_y_px=35,
        scanline_image_color_layers="stroke,decor",
        scanline_image_scale_pct=150,
        scanline_image_tint_strength_pct=30,
    )
    restored = style_from_dict(style_to_dict(style))
    assert restored.scanline_shape == "image"
    assert restored.scanline_image_path == "D:\\assets\\mark.webp"
    assert restored.scanline_image_band_enabled is False
    assert restored.scanline_image_offset_x_px == -60
    assert restored.scanline_image_offset_y_px == 35
    assert restored.scanline_image_color_layers == "stroke,decor"
    assert restored.scanline_image_scale_pct == 150
    assert restored.scanline_image_tint_strength_pct == 30
    # 新字段默认值：旧工程读入不受影响。
    fresh = style_from_dict({"scanline_shape": "image"})
    assert fresh.scanline_image_path == ""
    assert fresh.scanline_image_band_enabled is True
    assert fresh.scanline_image_offset_x_px == 0
    assert fresh.scanline_image_offset_y_px == 0
    assert fresh.scanline_image_color_layers == ""
    assert fresh.scanline_image_scale_pct == 100
    assert fresh.scanline_image_tint_strength_pct == 50


def test_normalize_scanline_image_layers_combinations() -> None:
    # 任意组合、乱序去重、未知 token 丢弃、空 → 原样绘制。
    assert normalize_scanline_image_layers("decor,solid,solid") == "solid,decor"
    assert normalize_scanline_image_layers("stroke") == "stroke"
    assert (
        normalize_scanline_image_layers("decor,solid,stroke,bogus")
        == "solid,stroke,decor"
    )
    assert normalize_scanline_image_layers("") == ""
    assert normalize_scanline_image_layers(None) == ""
    assert normalize_scanline_image_layers(42) == ""


def test_style_from_dict_validates_image_fields() -> None:
    restored = style_from_dict(
        {
            "scanline_shape": "image",
            "scanline_image_path": 7,
            "scanline_image_band_enabled": "off",
            "scanline_image_offset_x_px": 9999,
            "scanline_image_offset_y_px": -9999,
            "scanline_image_color_layers": "bogus",
        }
    )
    assert restored.scanline_image_path == ""
    assert restored.scanline_image_band_enabled is True
    assert restored.scanline_image_offset_x_px == 2000
    assert restored.scanline_image_offset_y_px == -2000
    assert restored.scanline_image_color_layers == ""
    # 非法形态回落普通高亮，不把未知字符串带进渲染端。
    assert style_from_dict({"scanline_shape": "wat"}).scanline_shape == "band"


def test_style_with_output_scanline_scales_image_offsets() -> None:
    style = _image_style(
        scanline_image_offset_x_px=-108,
        scanline_image_offset_y_px=54,
    )
    scaled = style_with_output_scanline(style, 2160)
    assert scaled.scanline_image_offset_x_px == -216
    assert scaled.scanline_image_offset_y_px == 108
    # 1080 输出原样返回同一对象。
    assert style_with_output_scanline(style, 1080) is style


# ---------------------------------------------------------------------------
# 参数解析与高亮带闸门
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 路径回退
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 帧解码（动图逐帧）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 绘制：位置/偏移/取色层级
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 全帧集成：utopia 不缩放 / 缺失回退 / GPU 闸门 / 布局签名
# ---------------------------------------------------------------------------


def test_scanline_image_fields_leave_layout_signature_intact() -> None:
    """图片参数是纯绘制字段：不进布局计划签名（避免整计划重建）。"""

    base = _image_style(scanline_image_path="x.png")
    toggled = replace(
        base,
        scanline_image_path="y.png",
        scanline_image_band_enabled=False,
        scanline_image_offset_x_px=120,
        scanline_image_offset_y_px=-90,
        scanline_image_color_layers="solid,stroke,decor",
    )
    assert (
        lyric_layout_style_signature(base, include_paint_fields=False)
        == lyric_layout_style_signature(toggled, include_paint_fields=False)
    )
    # 但行布局缓存签名必须包含它们（画面会变）。
    assert (
        lyric_layout_style_signature(base, include_paint_fields=True)
        != lyric_layout_style_signature(toggled, include_paint_fields=True)
    )


# ---------------------------------------------------------------------------
# 属性面板
# ---------------------------------------------------------------------------


def test_property_panel_scanline_image_group(qapp, tmp_path) -> None:
    """图片组仅 image 形态显示；回显路径/偏移/层级；缺失只提示不改 UI。"""

    from krok_helper.subtitle_render.frontend.properties.property_panel import (
        PropertyPanel,
    )

    marker = _marker_png(tmp_path / "mark.png")
    panel = PropertyPanel()
    try:
        style = _image_style(
            scanline_image_path=str(marker),
            scanline_image_band_enabled=False,
            scanline_image_offset_x_px=-60,
            scanline_image_offset_y_px=45,
            scanline_image_color_layers="solid,decor",
        )
        panel.set_style(style)
        group = panel._scanline_image_group
        assert group.isVisibleTo(group.parentWidget())
        # 显示绝对路径（不是文件名）；素材存在 → 无缺失提示。
        assert panel._scanline_image_path_edit.text() == str(marker)
        assert not panel._scanline_image_missing_label.isVisibleTo(group)
        assert panel._scanline_image_band_check.isChecked() is False
        assert panel._scanline_image_offset_x_control.value() == -60
        assert panel._scanline_image_offset_y_control.value() == 45
        assert {
            token: check.isChecked()
            for token, check in panel._scanline_image_layer_checks.items()
        } == {"solid": True, "stroke": False, "decor": True}

        # 素材缺失：仅出现红字提示，路径与所有设置原样保留。
        missing_style = _image_style(
            scanline_image_path=str(tmp_path / "gone.webp"),
            scanline_image_color_layers="stroke",
        )
        panel.set_style(missing_style)
        assert panel._scanline_image_missing_label.isVisibleTo(group)
        assert "回退普通高亮" in panel._scanline_image_missing_label.text()
        assert (
            panel._scanline_image_path_edit.text() == str(tmp_path / "gone.webp")
        )

        # 尺寸/上色强度回显。
        panel.set_style(
            _image_style(
                scanline_image_scale_pct=250,
                scanline_image_tint_strength_pct=20,
            )
        )
        assert panel._scanline_image_scale_control.value() == 250
        assert panel._scanline_image_tint_strength_control.value() == 20
        # 换图后路径框立即刷新（2026-10 用户口径：重选图片必须看到新路径）。
        from unittest.mock import patch

        other = tmp_path / "other.png"
        other.write_bytes(b"")
        with patch(
            "krok_helper.subtitle_render.frontend.properties"
            ".property_panel.QFileDialog.getOpenFileName",
            return_value=(str(other), ""),
        ):
            panel._choose_scanline_image()
        assert panel._style.scanline_image_path == str(other)
        assert panel._scanline_image_path_edit.text() == str(other)
        # 其它形态：组整体隐藏。
        panel.set_style(_image_style(scanline_shape="flame"))
        assert not group.isVisibleTo(group.parentWidget())
    finally:
        panel.deleteLater()


# ---------------------------------------------------------------------------
# GPU（Direct2D sidecar 实测，WARP 软件光栅保证确定性）
# ---------------------------------------------------------------------------

_GPU_MARKERS_DIR = None


def _gpu_track() -> TimingTrack:
    return TimingTrack(
        lines=[
            TimingLine(
                chars=[
                    TimingChar("A", 0),
                    TimingChar("B", 400),
                    TimingChar("C", 800),
                ],
                end_ms=1200,
            )
        ]
    )


def _gpu_style(**changes) -> Style:
    base = dict(
        entry_anim="none",
        exit_anim="none",
        sync_entry=False,
        sync_ending=False,
        sync_each_page=False,
        line_lead_in_ms=0,
        line_tail_ms=200,
        scanline_enabled=True,
        scanline_width_px=18,
        scanline_color="#40E0FF",
        scanline_glow_px=6,
        scanline_shape="image",
        font_family="Arial",
        font_family_latin="Arial",
        font_size_px=64,
        line_y_position="center",
        line_horizontal_layout="center",
    )
    base.update(changes)
    return Style(**base)


def _gpu_color_stats(payload: bytes, color: str, tolerance: int = 32,
                     alpha_min: int = 96):
    """RGBA8888 帧载荷里接近目标色的像素统计（数量 + 包围盒）。"""

    import numpy as np

    target = QColor(color)
    array = np.frombuffer(payload, dtype=np.uint8).reshape(-1, 4)
    mask = array[:, 3] >= alpha_min
    for channel, value in zip(
        (0, 1, 2), (target.red(), target.green(), target.blue())
    ):
        mask &= np.abs(array[:, channel].astype(int) - value) <= tolerance
    count = int(mask.sum())
    if count == 0:
        return 0, None
    indexes = np.nonzero(mask)[0]
    width = 1280
    xs = indexes % width
    ys = indexes // width
    return count, (
        int(xs.min()),
        int(ys.min()),
        int(xs.max()),
        int(ys.max()),
    )


def _gpu_tint_stats(payload: bytes, alpha_min: int = 24):
    """统计「青色调」像素（回读为预乘像素：半透明环存的是预乘色，按
    b/g 通道显著高于 r 的色调判定，而不是匹配原色值）。"""

    import numpy as np

    array = np.frombuffer(payload, dtype=np.uint8).reshape(-1, 4)
    mask = array[:, 3] >= alpha_min
    mask &= array[:, 2].astype(int) > array[:, 0].astype(int) + 30
    mask &= array[:, 1].astype(int) > array[:, 0].astype(int) + 30
    count = int(mask.sum())
    if count == 0:
        return 0, None
    indexes = np.nonzero(mask)[0]
    width = 1280
    xs = indexes % width
    ys = indexes // width
    return count, (
        int(xs.min()),
        int(ys.min()),
        int(xs.max()),
        int(ys.max()),
    )


