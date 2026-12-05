"""Per-character scale curves for the Utopia and zoom-pulse karaoke animations.

The property thumbnails sample these curves to draw the motion previews; the
Skia renderer carries the same constants in its scene IR.
"""

from __future__ import annotations

from krok_helper.subtitle_render.domain.models import (
    ZOOM_PULSE_PEAK_PCT_DEFAULT,
    Style,
    clamp_zoom_pulse_peak_pct,
)

UTOPIA_WIPE_OVER_RATIO = 1.15
UTOPIA_WIPE_OVER_TIME_RATIO = 0.25
UTOPIA_WIPE_OVER_TIME_LIMIT_MS = 100
# 整字放大（zoom_pulse）：整个唱字期间缓出放大到峰值，唱字结束后
# 固定 ZOOM_PULSE_SHRINK_MS 缓入缩回。曲线用多项式近似贝塞尔
# （缓出 1-(1-p)^n / 缓入 1-q^n），峰值两侧导数为 0，停留感最强；
# 阶数 n 由 Style.zoom_pulse_curve_level（0~5）调节，0/1 为线性；
# 峰值倍数由 Style.zoom_pulse_peak_pct（100~200，默认 125 = 1.25×）调节。
ZOOM_PULSE_PEAK_RATIO = ZOOM_PULSE_PEAK_PCT_DEFAULT / 100.0
ZOOM_PULSE_SHRINK_MS = 300
ZOOM_PULSE_DEFAULT_CURVE_LEVEL = 1


def is_utopia_wiping(t_ms: int, char_start_ms: int, char_end_ms: int) -> bool:
    return char_start_ms < t_ms < char_end_ms and char_start_ms != char_end_ms


def utopia_wipe_scale(t_ms: int, char_start_ms: int, char_end_ms: int) -> float:
    if not is_utopia_wiping(t_ms, char_start_ms, char_end_ms):
        return 1.0
    over_ms = min(
        int((char_end_ms - char_start_ms) * UTOPIA_WIPE_OVER_TIME_RATIO),
        UTOPIA_WIPE_OVER_TIME_LIMIT_MS,
    )
    if over_ms <= 0:
        return 1.0
    peak_ms = char_start_ms + over_ms
    if t_ms <= peak_ms:
        progress = (t_ms - char_start_ms) / over_ms
    else:
        release_ms = max(char_end_ms - peak_ms, 1)
        progress = (char_end_ms - t_ms) / release_ms
    return 1.0 + (UTOPIA_WIPE_OVER_RATIO - 1.0) * min(max(progress, 0.0), 1.0)


def is_zoom_pulse_active(t_ms: int, char_start_ms: int, char_end_ms: int) -> bool:
    return (
        char_start_ms != char_end_ms
        and char_start_ms < t_ms < char_end_ms + ZOOM_PULSE_SHRINK_MS
    )


def zoom_pulse_curve_level(style: Style) -> int:
    """Clamp the zoom-pulse easing order to the supported 0..5 range."""
    try:
        level = int(style.zoom_pulse_curve_level)
    except (AttributeError, TypeError, ValueError):
        return ZOOM_PULSE_DEFAULT_CURVE_LEVEL
    return max(0, min(5, level))


def zoom_pulse_peak_ratio(style: Style) -> float:
    """Resolve the zoom-pulse peak magnification from ``Style.zoom_pulse_peak_pct``."""
    pct = clamp_zoom_pulse_peak_pct(
        getattr(style, "zoom_pulse_peak_pct", ZOOM_PULSE_PEAK_PCT_DEFAULT)
    )
    return pct / 100.0


def zoom_pulse_wipe_scale(
    t_ms: int,
    char_start_ms: int,
    char_end_ms: int,
    curve_level: int = ZOOM_PULSE_DEFAULT_CURVE_LEVEL,
    peak_ratio: float = ZOOM_PULSE_PEAK_RATIO,
) -> float:
    if not is_zoom_pulse_active(t_ms, char_start_ms, char_end_ms):
        return 1.0
    level = max(0, min(5, int(curve_level)))
    if t_ms < char_end_ms:
        # 缓出：起点快速离开 1.0，逼近峰值时导数→0（峰值停留）。
        progress = (t_ms - char_start_ms) / (char_end_ms - char_start_ms)
        eased = progress if level <= 0 else 1.0 - (1.0 - progress) ** level
        return 1.0 + (peak_ratio - 1.0) * eased
    # 缓入：刚唱完时导数≈0（继续停留在峰值附近），结尾快速落回 1.0。
    shrink = (t_ms - char_end_ms) / ZOOM_PULSE_SHRINK_MS
    eased = 1.0 - shrink if level <= 0 else 1.0 - shrink**level
    return 1.0 + (peak_ratio - 1.0) * eased


def shape_active_index_and_phase(elapsed: int, duration: int, count: int) -> tuple[int, float]:
    """Return which signal-cue lamp is lit and its fade phase (counting down)."""
    if duration <= 0 or count <= 1:
        return 0, 1.0
    if elapsed >= duration:
        return -1, 1.0
    raw = ((duration - max(elapsed, 0)) * count) / duration
    active_index = max(0, min(count - 1, int(raw)))
    phase = raw - active_index
    return active_index, max(0.0, min(phase, 1.0))
