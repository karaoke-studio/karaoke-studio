"""The image-only FFmpeg graph shared by preview and export."""

from __future__ import annotations

from math import ceil, cos, hypot, radians, sin

from PyQt6.QtGui import QColor

from ..domain.background import BackgroundSource, ImagePlacement


def _color_filters(placement: ImagePlacement) -> list[str]:
    """Work in straight RGB. Neither the colour matrix nor the lookup table alters alpha."""
    filters = []
    if placement.saturation_pct != 100:
        # Interpolate each channel away from Rec. 709 luma. At zero saturation
        # the three rows are identical, including for transparent artwork.
        saturation = placement.saturation_pct / 100
        matrix = []
        for output in "rgb":
            for channel, weight in zip("rgb", (0.2126, 0.7152, 0.0722)):
                gain = (1 - saturation) * weight + (saturation if channel == output else 0)
                matrix.append(f"{output}{channel}={gain:.6f}")
        filters.append("colorchannelmixer=" + ":".join(matrix))
    if placement.brightness_pct or placement.contrast_pct != 100 or placement.overlay_pct:
        # Contrast pivots around mid-grey. Brightness fades towards black/white,
        # then a uniform tint is mixed in. FFmpeg evaluates this once per LUT entry.
        contrast = placement.contrast_pct / 100
        brightness = placement.brightness_pct / 100
        tint = placement.overlay_pct / 100
        gain = (1 - abs(brightness)) * (1 - tint)
        base = 255 * max(brightness, 0) * (1 - tint)
        level = f"clip((val-127.5)*{contrast}+127.5,0,255)*{gain:.6f}"
        rgb = QColor(placement.overlay_color).getRgb()[:3]
        filters.append("lutrgb=" + ":".join(
            f"{ch}='floor({level}+{base + tint * value:.6f}+0.5)'" for ch, value in zip("rgb", rgb)
        ))
    return filters


def _spatial_masks(placement: ImagePlacement, width: int, height: int) -> str:
    """Anchor the fades to the output, even on a zoomed, rotated or offset picture."""
    if not (placement.vignette_pct or placement.gradient_pct):
        return ""
    # Render each smooth mask once, independent of the media clock. One narrow
    # strip suffices for a linear ramp. A square radial map fits any aspect ratio.
    masks = []
    if placement.vignette_pct:
        radius = "sqrt((pow(2*X/(W-1)-1,2)+pow(2*Y/(H-1)-1,2))/2)"
        extent = placement.vignette_range_pct / 100
        fade = f"pow(max(0,1-(1-{radius})/{extent}),2)"
        masks.append(("384x384", "bilinear", "#000000", placement.vignette_pct, fade))
    if placement.gradient_pct:
        direction = placement.gradient_direction
        vertical = direction in ("up", "down")
        size = f"2x{height}" if vertical else f"{width}x2"
        distance = "Y/max(1,H-1)" if vertical else "X/max(1,W-1)"
        if direction in ("down", "right"):
            distance = f"1-{distance}"
        fade = f"max(0,1-({distance})/{placement.gradient_range_pct / 100})"
        masks.append((size, "neighbor", placement.gradient_color, placement.gradient_pct, fade))

    # Save the photo's coverage before painting the masks. Applying them to RGB
    # alone keeps the matte and transparent holes untouched, even at 100% strength.
    graph = ["split[photo][coverage]", "[coverage]alphaextract[opacity]", "[photo]format=rgb24[pixels0]"]
    # This is the inverse of the final centred placement on the matte.
    x = f"ceil((W-w)/2)-({placement.offset_x_px})"
    y = f"ceil((H-h)/2)-({placement.offset_y_px})"
    for i, (size, flags, color, strength, fade) in enumerate(masks):
        r, g, b, _ = QColor(color).getRgb()
        graph.append(
            f"nullsrc=s={size}:r=1:d=1,format=gbrap,geq=r={r}:g={g}:b={b}:"
            f"a='floor(255*{strength / 100}*{fade}+0.5)',"
            f"scale={width}:{height}:flags={flags},format=rgba[shade{i}]"
        )
        graph.append(f"[pixels{i}][shade{i}]overlay=x={x}:y={y}:format=rgb:eval=init[pixels{i + 1}]")
    graph.append(f"[pixels{len(masks)}][opacity]alphamerge")
    return "," + ";".join(graph)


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
    if placement.has_color_effects and not angle and step == 1 and not frost:
        # Zoomed artwork can be much larger than the canvas. Keep just the
        # visible span before colour processing. The ceil matches floor on the
        # matte for odd widths. Preserve the original grain grid when frosted.
        filters.append(f"crop=w='min(iw,{span_x})':h='min(ih,{span_y})':x=ceil((iw-ow)/2):y=ceil((ih-oh)/2)")
    if frost or placement.has_color_effects:
        filters.append("unpremultiply=inplace=1")
    if frost:
        # Fixed luma noise, never chroma or alpha. Apply before the matte, so
        # fully transparent areas and the base colour stay perfectly clean.
        strength = max(1, round(frost * 0.44))
        filters.extend(("format=yuva444p", f"noise=c0s={strength}:c0f=u:c0_seed=42", "format=rgba"))
    filters.extend(_color_filters(placement))
    return ",".join(filters) + _spatial_masks(placement, width, height)


def image_background_filter(source: BackgroundSource, width: int, height: int) -> str:
    """Produce a single opaque canvas at the original picture's timestamps."""
    placement = source.image_placement
    color = QColor(placement.base_color).name()
    alpha = "straight" if placement.frost_pct or placement.has_color_effects else "premultiplied"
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
