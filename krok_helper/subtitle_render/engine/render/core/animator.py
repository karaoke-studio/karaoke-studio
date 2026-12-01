"""入场 / 退场动画关键帧插值。"""

from __future__ import annotations

import math
from dataclasses import dataclass

from krok_helper.subtitle_render.domain.models import Style, effective_karaoke_animation


@dataclass(frozen=True)
class LineAnimationState:
    opacity: float = 1.0
    dx: float = 0.0
    dy: float = 0.0
    squash: float = 0.0


def pudding_pose(visible: float, duration_ms: int, font_px: float, *, entering: bool) -> LineAnimationState:
    """以可见度相位求一次落地压缩、回弹或起跳，短保护窗口成比例减小行程。"""
    if duration_ms <= 0 or visible >= 0.94:
        return LineAnimationState()

    def ramp(start: float, end: float) -> float:
        t = min(1.0, max(0.0, (visible - start) / (end - start)))
        return t * t * (3.0 - 2.0 * t)

    amplitude = min(1.0, max(0, duration_ms) / 160.0)
    if entering:
        squash = ramp(0.24, 0.44) - 1.30 * ramp(0.44, 0.69) + 0.30 * ramp(0.69, 0.94)
    else:
        # 退场从右端向左读曲线：先下蹲，再拉伸离地、淡出。
        squash = -0.30 * ramp(0.08, 0.30) + 1.30 * ramp(0.30, 0.60) - ramp(0.60, 0.94)
    dy = -0.30 * font_px * amplitude * (1.0 - ramp(0.0, 0.38))
    return LineAnimationState(opacity=ramp(0.0, 0.27), dy=dy, squash=amplitude * squash)


def scale_pudding(painter, bounds, font_px: float, squash: float) -> None:
    """以下缘中点为固定锚点；限制长行、长列两端的最大位移。"""
    if not squash or bounds.isEmpty():
        return
    anchor_x, anchor_y = bounds.center().x(), bounds.bottom()
    scale_x = 1.0 + squash * min(0.075, 0.45 * font_px / max(bounds.width(), 1.0))
    scale_y = 1.0 - squash * min(0.18, 0.45 * font_px / max(bounds.height(), 1.0))
    painter.translate(anchor_x, anchor_y)
    painter.scale(scale_x, scale_y)
    painter.translate(-anchor_x, -anchor_y)


def line_animation_state(
    style: Style,
    *,
    t_ms: int,
    display_start_ms: int,
    display_end_ms: int,
    lane: int | None,
    entry_only: bool = False,
) -> LineAnimationState:
    """Return opacity and translation for the current display line.

    ``entry_only=True`` 只取入场分量（native 侧 ``lineEntryAnimationAt``
    镜像）：auto 档指示灯跟随行入场动画与正文同步出现，但退场不跟随
    （独立悬浮模块靠自身倒计时转场完成渐变消失）。
    """
    opacity = 1.0
    dx = 0.0
    dy = 0.0
    squash = 0.0

    entry_duration = max(style.entry_lead_ms, 0)
    if style.entry_anim != "none" and entry_duration > 0:
        progress = _ease_out(_progress(t_ms - display_start_ms, entry_duration))
        if style.entry_anim == "pudding_bounce":
            pose = pudding_pose(_progress(t_ms - display_start_ms, entry_duration), entry_duration,
                                style.font_size_px, entering=True)
            opacity *= pose.opacity
            dy += pose.dy
            squash += pose.squash
        elif style.entry_anim == "fade":
            opacity *= progress
        elif style.entry_anim == "slide_in":
            opacity *= progress
            direction = -1.0 if lane in {None, 0} else 1.0
            dx += direction * (1.0 - progress) * _slide_distance(style)
        elif style.entry_anim == "rise":
            opacity *= progress
            dy += (1.0 - progress) * _rise_distance(style)

    if entry_only:
        return LineAnimationState(
            opacity=max(0.0, min(1.0, opacity)),
            dx=dx,
            dy=dy, squash=squash,
        )

    exit_duration = max(style.exit_fade_ms, 0)
    if style.exit_anim != "none" and exit_duration > 0:
        remaining = _ease_in(_progress(display_end_ms - t_ms, exit_duration))
        if style.exit_anim == "pudding_bounce":
            pose = pudding_pose(_progress(display_end_ms - t_ms, exit_duration), exit_duration,
                                style.font_size_px, entering=False)
            opacity *= pose.opacity
            dy += pose.dy
            squash += pose.squash
        elif style.exit_anim == "fade":
            opacity *= remaining
        elif style.exit_anim == "slide_out":
            opacity *= remaining
            direction = -1.0 if lane in {None, 0} else 1.0
            dx += direction * (1.0 - remaining) * _slide_distance(style)
        elif style.exit_anim == "rise":
            opacity *= remaining
            dy -= (1.0 - remaining) * _rise_distance(style)

    return LineAnimationState(
        opacity=max(0.0, min(1.0, opacity)),
        dx=dx,
        dy=dy, squash=squash,
    )


def _progress(elapsed_ms: int, duration_ms: int) -> float:
    if duration_ms <= 0:
        return 1.0
    return max(0.0, min(1.0, elapsed_ms / duration_ms))


def _ease_out(value: float) -> float:
    return 1.0 - (1.0 - value) * (1.0 - value)


def _ease_in(value: float) -> float:
    return value * value


def _slide_distance(style: Style) -> float:
    return max(style.font_size_px * 0.9, 36.0)


def _rise_distance(style: Style) -> float:
    return max(style.font_size_px * 0.35, 18.0)


# utopia 退场相位 y_travel = sin(π·local/2)·amp（painter._char_transition_state），
# amp = frame_height/15；intro 相位另有 1.3×放大，与旋转一并按 glyph_span_em×字号
# 近似（常规字形 1.5em；矢量导唱符可远宽于 1em，由调用方按实际轮廓对角线传入）。
def _utopia_excursion(
    frame_height: float, font_px: float, glyph_span_em: float
) -> float:
    height = float(frame_height) if frame_height and frame_height > 0 else 1080.0
    return height / 15.0 + font_px * max(glyph_span_em, 1.5)


def max_line_animation_excursion(
    style: Style,
    frame_height: float,
    *,
    font_size_px: float | None = None,
    glyph_span_em: float = 1.5,
) -> float | None:
    """任一帧内动画能把内容移出静止纵向包络的最大距离（像素，向上或向下）。

    导出条带/多带预扫只按采样时刻取并集，动画峰值可能落在采样间隙之间；
    该上界并入安全边后，条带对任意帧都不会裁掉可见像素。slide/char_fade
    无纵向位移。

    ``font_size_px``：工程内实际可能出现的最大字号（角色方案 / 行内配色 /
    注音可把字号覆盖到远超全局样式）。utopia 的 1.3×放大与 rise 的行程都
    按字形尺寸缩放，缺省时仅取 ``style.font_size_px`` 会低估大字号角色。

    ``glyph_span_em``：utopia 旋转/放大的字形纵向包络（em 单位）。常规字形
    用默认 1.5；行内矢量导唱符的 SVG 轮廓可远宽于 1em，旋转后的纵向包络
    按其路径对角线长度估算，由调用方传入。

    返回 ``None`` 表示无可靠上界，调用方必须禁用条带/多带优化退回整帧：
    char_drip / spin_flip 逐字剪切（``tan`` 接近 90°，char_drip 还保持
    原字号不缩放）的纵向包络 ≈ skew×字形宽度——首帧 skew 可达 ~19×，
    且行内混合字号使字形宽度无法约束。
    """
    anims = {style.entry_anim, style.exit_anim}
    # scatter_out 带逐字旋转飞散（纵向包络随旋转角增长，无法给出可靠上界），
    # 与 char_drip / spin_flip 同口径：禁用条带/多带优化退回整帧。
    if anims & {
        "char_drip", "spin_flip", "scatter_out", "pudding_bounce",
        "glow_in", "glow_out", "stretch_in", "stretch_out",
        "assemble_in", "dissolve_out", "wind_dissolve", "crystal_shatter",
    }:
        return None
    font_px = max(
        float(getattr(style, "font_size_px", 0.0) or 0.0),
        float(font_size_px) if font_size_px is not None else 0.0,
        0.0,
    )
    excursion = 0.0
    if "noise" in anims:
        excursion = max(excursion, math.ceil(font_px * 0.23) + 1)
    if "rise" in anims:
        excursion = max(excursion, max(font_px * 0.35, 18.0))
    if "wave_in" in anims:
        excursion = max(excursion, max(font_px * 0.5, 24.0))
    if "utopia" in anims or effective_karaoke_animation(style) == "utopia":
        excursion = max(
            excursion, _utopia_excursion(frame_height, font_px, glyph_span_em)
        )
    if not math.isfinite(excursion) or excursion < 0.0:
        return 0.0
    return excursion
