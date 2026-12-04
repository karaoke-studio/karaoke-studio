"""Backend-neutral preview quality tiers and raster target sizing.

Shared by every subtitle preview path (Skia and the legacy renderers), so it
must not import any renderer module.
"""

from __future__ import annotations


PREVIEW_QUALITY_OPTIONS: tuple[tuple[str, str, float], ...] = (
    ("low", "流畅（1/4）", 0.25),
    ("medium", "均衡（1/2）", 0.5),
    ("high", "清晰（1/1）", 1.0),
)
DEFAULT_PREVIEW_QUALITY = "high"
_PREVIEW_QUALITY_SCALES = {
    key: scale for key, _label, scale in PREVIEW_QUALITY_OPTIONS
}


def normalize_preview_quality(value: object) -> str:
    """Return a stable preview-quality key, falling back to full quality."""
    key = str(value or "").strip().lower()
    return key if key in _PREVIEW_QUALITY_SCALES else DEFAULT_PREVIEW_QUALITY


def preview_quality_render_scale(display_scale: float, quality: object) -> float:
    """Cap subtitle raster scale for a quality tier without invisible oversampling.

    Full quality deliberately preserves the existing display-native behaviour,
    including DPR > 1 for a small project shown in a large window. Lower tiers
    follow N3's 1/4 and 1/2 project-space render targets, capped by the actual
    display scale so a small preview never renders pixels it cannot show.
    """
    safe_display_scale = max(float(display_scale or 1.0), 0.01)
    key = normalize_preview_quality(quality)
    if key == DEFAULT_PREVIEW_QUALITY:
        return safe_display_scale
    return max(min(safe_display_scale, _PREVIEW_QUALITY_SCALES[key]), 0.01)


# sidecar 渲染纹理的单边硬上限（gpu_resize_target 的 1..8192 校验）。
# 超限的尺寸在源头按比例降 dpr：预览显示像素数是窗口物理像素，本来就
# 渲染不到更多（2026-10 实测：4K 工程 × 高 DPR 拖大窗口时越限报错 →
# 杀进程重启链 2.5s/次 × 5 连败 ≈ 12 秒卡顿 + 降级弹窗）。
_RENDER_TARGET_MAX_DIMENSION = 8192


def preview_render_target_size(
    logical_width: int,
    logical_height: int,
    device_pixel_ratio: float,
) -> tuple[int, int, float]:
    """Return physical image size + normalized DPR for async preview rendering."""
    logical_w = max(int(logical_width), 1)
    logical_h = max(int(logical_height), 1)
    dpr = max(float(device_pixel_ratio or 1.0), 0.01)
    dpr = min(
        dpr,
        _RENDER_TARGET_MAX_DIMENSION / max(logical_w, logical_h),
    )
    return (
        max(int(round(logical_w * dpr)), 1),
        max(int(round(logical_h * dpr)), 1),
        dpr,
    )
