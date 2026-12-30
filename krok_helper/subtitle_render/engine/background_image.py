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


def _bloom(width: int, height: int, strength: int) -> str:
    """Screen a soft copy of the highlights over the original, preserving its alpha."""
    knee = "clip((val-148)*255/107,0,255)"
    light = ":".join(f"{ch}='{knee}'" for ch in "rgb")
    sigma = max(1.0, min(width, height) * .022)
    return (
        "format=gbrap,split[sharp][highlights];"
        f"[highlights]lutrgb={light},gblur=sigma={sigma:.4f}:steps=3:planes=7[glow];"
        f"[sharp][glow]blend=c0_mode=screen:c1_mode=screen:c2_mode=screen:all_opacity={strength / 100:.4f}"
    )


def _spatial_masks(placement: ImagePlacement, width: int, height: int) -> str:
    """Anchor the fades to the output, even on a zoomed, rotated or offset picture."""
    if not (placement.vignette_pct or placement.gradient_pct or placement.light_leak_pct):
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
    if placement.light_leak_pct:
        # A short bright rim inside a broader amber spill. Both decay before the centre.
        spill = "0.65*exp(-pow(X/W*3.7,2)-pow((Y/H-0.25)*1.85,2))"
        rim = "0.73*exp(-pow((X/W-0.015)*17,2)-pow((Y/H-0.34)*2.5,2))"
        masks.append(("256x144", "bilinear", "#ff6327", placement.light_leak_pct, spill))
        masks.append(("256x144", "bilinear", "#ffe292", placement.light_leak_pct, rim))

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


def _straight_alpha(placement: ImagePlacement) -> bool:
    return bool(placement.frost_pct or placement.has_color_effects
                or placement.has_atmosphere or placement.light_flow_pct)


def _picture_filters(placement: ImagePlacement, width: int, height: int, cover: bool) -> str:
    w, h = placement.fit_size(width, height)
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
    if _straight_alpha(placement) and not angle and step == 1 and not frost:
        # Zoomed artwork can be much larger than the canvas. Keep just the
        # visible span before colour processing. The ceil matches floor on the
        # matte for odd widths. Preserve the original grain grid when frosted.
        filters.append(f"crop=w='min(iw,{span_x})':h='min(ih,{span_y})':x=ceil((iw-ow)/2):y=ceil((ih-oh)/2)")
    if _straight_alpha(placement):
        filters.append("unpremultiply=inplace=1")
    if placement.bloom_pct:
        filters.append(_bloom(width, height, placement.bloom_pct))
    if frost or placement.grain_pct:
        # Fixed luma noise, never chroma or alpha. Apply before the matte, so
        # fully transparent areas and the base colour stay perfectly clean.
        strength = max(1, round(hypot(frost * .44, placement.grain_pct * .65)))
        filters.extend(("format=yuva444p", f"noise=c0s={strength}:c0f=u:c0_seed=42", "format=rgba"))
    filters.extend(_color_filters(placement))
    return ",".join(filters) + _spatial_masks(placement, width, height)


def _moving_light(p: ImagePlacement, width: int, height: int, seconds: str) -> str:
    """Move a feathered pool of light over the photo, retaining its original coverage."""
    # Generate one small soft texture, not a full-resolution expression per frame.
    phase = f"(2*PI*{seconds}/20)"
    falloff = "pow(sin(PI*X/(W-1))*sin(PI*Y/(H-1)),2)"
    x = f"ceil((W-w)/2)-({p.offset_x_px})+{width * .38:.3f}*sin({phase})"
    y = f"ceil((H-h)/2)-({p.offset_y_px})-{height * .30:.3f}*cos({phase})"
    return (
        ",split[unlit][shape];[shape]alphaextract[silhouette];[unlit]format=rgb24[subject];"
        "nullsrc=s=256x144:r=1:d=1,format=gbrap,"
        f"geq=r=255:g=229:b=185:a='round({p.light_flow_pct * .56:.4f}*{falloff})',"
        f"scale={width}:{height}:flags=bilinear,format=rgba[light];"
        f"[subject][light]overlay=x='{x}':y='{y}':format=rgb[lit];[lit][silhouette]alphamerge"
    )


def _camera(p: ImagePlacement, seconds: str) -> str:
    """Move the viewport with fractional pixels. The extra margin covers the entire pan."""
    # Mapping the four corners avoids zoompan's integer crop jumps at low speeds.
    breath = f"{p.breath_pct / 400:.6f}*(1-cos(2*PI*{seconds}/24))"
    margin = f"({p.drift_pct / 200:.6f}+{breath})"
    shift = f"({p.drift_pct / 200:.6f}*sin(2*PI*{seconds}/30))"
    left, right = f"W*({shift}-{margin})", f"W*(1+{shift}+{margin})"
    top, bottom = f"H*(-0.35*{shift}-{margin})", f"H*(1-0.35*{shift}+{margin})"
    return (
        ",format=gbrp,perspective=sense=destination:eval=frame:"
        f"x0='{left}':y0='{top}':x1='{right}':y1='{top}':"
        f"x2='{left}':y2='{bottom}':x3='{right}':y3='{bottom}',format=rgb24"
    )


def image_background_filter(
    source: BackgroundSource, width: int, height: int, *, cadence: str = "", clock: str = "0",
    still_ticks: bool = False,
) -> str:
    """Prepare one canvas. The optional output cadence precedes all time-varying passes.

    Both overlay (n) and perspective (on) count from one. The clock expression
    is shared with preview, where a seek can start the graph at any millisecond.
    """
    placement = source.image_placement.for_source(source.kind)
    color = QColor(placement.base_color).name()
    alpha = "straight" if _straight_alpha(placement) else "premultiplied"
    picture = _picture_filters(placement, width, height, source.image_fit == "cover")
    inputs = "split[matte_src][picture_src];"
    if still_ticks:
        # Preview supplies one tiny matte frame per requested time. The photo and
        # its static effects stay resident, without queuing frames while paused.
        inputs = "[0:v]null[picture_src];[1:v]null[matte_src];"
        picture += ",loop=loop=-1:size=1,setpts=N"
    matte_timing = ""
    if placement.light_flow_pct:
        # Both inputs must advance on the output clock, even during a long GIF frame.
        matte_timing, cadence = cadence, ""
        picture += matte_timing + _moving_light(placement, width, height, clock.format(frame="(n-1)"))
    camera = ""
    if placement.breath_pct or placement.drift_pct:
        camera = _camera(placement, clock.format(frame="(on-1)"))
    # Derive the matte from the picture even for variable-delay GIFs. RGB
    # overlay keeps odd-pixel offsets exact. Neither layer contains subtitles.
    return (
        f"{inputs}"
        f"[matte_src]scale={width}:{height}:flags=neighbor,format=rgb24,setsar=1,"
        f"drawbox=color={color}:t=fill{matte_timing}[matte];"
        f"[picture_src]{picture}[picture];"
        f"[matte][picture]overlay=x=floor((W-w)/2)+{placement.offset_x_px}:"
        f"y=floor((H-h)/2)+{placement.offset_y_px}:format=rgb:alpha={alpha}:shortest=1,format=rgb24"
        f"{cadence}{camera}"
    )
