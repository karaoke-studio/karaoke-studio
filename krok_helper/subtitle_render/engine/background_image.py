"""The image-only FFmpeg graph shared by preview and export."""

from __future__ import annotations

from math import ceil, cos, hypot, radians, sin

from PyQt6.QtGui import QColor

from ..domain.background import BackgroundSource


def _picture_filters(source: BackgroundSource, width: int, height: int) -> str:
    placement = source.image_placement
    w, h = placement.fit_size(width, height)
    cover = source.image_fit == "cover"
    degrees = placement.rotation_deg
    # Frost adds its own diffusion. Independent Gaussian variances add.
    frost = placement.frost_pct
    sigma = hypot(placement.blur_px, min(width, height) * frost / 5000)
    span_x = width + 2 * abs(placement.offset_x_px)
    span_y = height + 2 * abs(placement.offset_y_px)
    # Large blurs need little detail. When the picture covers the entire
    # visible area, diffuse at reduced resolution, then restore the exact
    # canvas size before adding grain. Keep exposed edges at full resolution.
    step = 1
    if cover and span_x <= w and span_y <= h:
        step = max(1, min(8, int(sigma / 2.5), min(width, height) // 64))
        w, h = ceil(w / step), ceil(h / step)
    filters = ["format=gbrap"]
    if placement.opacity_pct != 100:
        filters.append(f"colorchannelmixer=aa={placement.opacity}")
    # Resample premultiplied RGB and alpha together to avoid transparent colour fringes.
    filters.append("premultiply=inplace=1")
    if abs(degrees) == 90:
        filters.append("transpose=clock" if degrees > 0 else "transpose=cclock")
    elif abs(degrees) == 180:
        filters.extend(("hflip", "vflip"))

    angle = radians(degrees) if degrees % 90 else 0
    if angle:
        c, s = abs(cos(angle)), abs(sin(angle))
        if cover:
            # The unrotated image must cover the inverse-rotated canvas.
            w, h = ceil(w * c + h * s), ceil(h * c + w * s)
        else:
            # Fit the bounding box of the rotated image, including its corners.
            ratio = f"min({w}/(iw*{c}+ih*{s}),{h}/(iw*{s}+ih*{c}))"
            filters.append(f"scale=w='max(1,round(iw*{ratio}))':h='max(1,round(ih*{ratio}))':flags=bilinear")
    if cover or not angle:
        fit = "increase" if cover else "decrease"
        filters.append(f"scale={w}:{h}:force_original_aspect_ratio={fit}:flags=bilinear")
    filters.extend(("format=gbrap", "setsar=1"))

    if sigma:
        filters.append(f"gblur=sigma={sigma / step:.6f}:steps=3")
    if angle:
        # Keep only the portion that can intersect the output after translation.
        filters.append(
            f"rotate={angle}:ow='min({ceil(span_x / step)},ceil(rotw({angle})))'"
            f":oh='min({ceil(span_y / step)},ceil(roth({angle})))':fillcolor=black@0"
        )
    elif step > 1:
        filters.append(f"crop={ceil(span_x / step)}:{ceil(span_y / step)}")
    if step > 1:
        filters.extend((f"scale={span_x}:{span_y}:flags=bilinear", "format=gbrap"))
    if frost:
        # Fixed luma noise, never chroma or alpha. Apply before the matte, so
        # fully transparent areas and the base colour stay perfectly clean.
        strength = max(1, round(frost * 0.44))
        filters.extend(("unpremultiply=inplace=1", "format=yuva444p",
                        f"noise=c0s={strength}:c0f=u:c0_seed=42", "format=rgba"))
    return ",".join(filters)


def image_background_filter(source: BackgroundSource, width: int, height: int) -> str:
    """Produce a single opaque canvas at the original picture's timestamps."""
    placement = source.image_placement
    color = QColor(placement.base_color).name()
    alpha = "straight" if placement.frost_pct else "premultiplied"
    # Derive the matte from the picture even for variable-delay GIFs. RGB
    # overlay keeps odd-pixel offsets exact. Neither layer contains subtitles.
    return (
        "split[matte_src][picture_src];"
        f"[matte_src]scale={width}:{height}:flags=neighbor,format=rgb24,setsar=1,"
        f"drawbox=color={color}:t=fill[matte];"
        f"[picture_src]{_picture_filters(source, width, height)}[picture];"
        f"[matte][picture]overlay=x=floor((W-w)/2)+{placement.offset_x_px}:"
        f"y=floor((H-h)/2)+{placement.offset_y_px}:format=rgb:alpha={alpha}:shortest=1,format=rgb24"
    )
