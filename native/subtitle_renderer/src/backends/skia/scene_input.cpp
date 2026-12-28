#include "scene_input.h"
#include "../render_backend.h"
#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iterator>

namespace krok::subtitle::native {
namespace {
std::filesystem::path fontPath(const std::wstring& value) {
    // Legacy model strings are wide; the shared Skia core never sees this ABI.
    std::u32string scalars;
    for (std::size_t i = 0; i < value.size(); ++i) {
        char32_t c = value[i];
        if (c >= 0xd800 && c <= 0xdbff && i + 1 < value.size()) {
            const char32_t low = value[++i];
            if (low < 0xdc00 || low > 0xdfff) throw BackendError("Invalid font path Unicode");
            c = 0x10000 + ((c - 0xd800) << 10) + low - 0xdc00;
        }
        if (c > 0x10ffff || (c >= 0xd800 && c <= 0xdfff)) throw BackendError("Invalid font path Unicode");
        scalars.push_back(c);
    }
    return std::filesystem::path(scalars);
}
std::uint32_t argb(const RgbaColor& c) {
    return (std::uint32_t(c.alpha) << 24) | (std::uint32_t(c.red) << 16) | (std::uint32_t(c.green) << 8) | c.blue;
}
void supportedStyle(const TextStyle& s, bool canonical, const SkiaPaintCapabilities& caps) {
    const int outlineLayers = caps.outlineLayers;
    const auto gradient = [](const PaintStyle& paint) {
        return !paint.stops.empty() && isGradientMode(paint.mode);
    };
    const auto supportedBodyFill = [&](const PaintStyle& paint) {
        return paint.mode == "solid" || (caps.bodyGradients && (gradient(paint) || isMaterialMode(paint.mode)))
            || (caps.imageFills && paint.mode == "image");
    };
    const auto supportedOutline = [&](const PaintStyle& paint) {
        return paint.mode == "solid" || (caps.outlineGradients && (gradient(paint) || isMaterialMode(paint.mode)))
            || (caps.imageFills && paint.mode == "image");
    };
    const auto supportedDecoration = [&](bool after) {
        const auto kind = s.decorationKindForState(after);
        if (kind == "none") return true;
        const auto shadow = [&] {
            const auto& paint = after ? s.afterDecorPaint : s.beforeDecorPaint;
            return caps.staticShadow && (supportsSkiaShadowPaint(paint, caps.bodyShadowGradients)
                    || (paint.mode == "image" && caps.bodyShadowImages))
                && std::isfinite(s.shadowOffsetXForState(after)) && std::isfinite(s.shadowOffsetYForState(after))
                && std::isfinite(s.shadowBlur) && s.shadowBlur >= 0.f
                && std::isfinite(s.shadowSpread) && s.shadowSpread >= 0.f
                && std::isfinite(s.shadowBeforeBlur) && s.shadowBeforeBlur >= 0.f
                && std::isfinite(s.shadowBeforeSpread) && s.shadowBeforeSpread >= 0.f;
        };
        if (kind == "shadow") return shadow();
        // Ganesh's pinned blur image filter clamps larger sigmas.
        const float radius = after ? s.glowAfterRadius : s.glowBeforeRadius;
        const auto& glowPaint = after ? s.afterGlowPaint : s.beforeGlowPaint;
        const bool glow = caps.staticGlow && (supportsSkiaGlowPaint(glowPaint, caps.glowPaints) || glowPaint.mode == "image")
            && std::isfinite(radius) && radius <= 532.f;
        return (kind == "glow" && glow) || (kind == "both" && shadow() && glow);
    };
    if ((canonical ? (s.layoutSemantics != "legacy" && s.layoutSemantics != "n3_1074") : s.layoutSemantics != "legacy")
        || (s.vertical && !canonical) || (s.rightToLeft && !canonical) || s.laneCount < 1 || s.laneCount > 32
        || (!canonical && (s.dualLineLayout || s.laneCount != 1))
        || (canonical && s.smartHorizontal != "none" && s.smartHorizontal != "center_position" && s.smartHorizontal != "equal_margins")
        || (s.alignment != "left" && s.alignment != "center" && s.alignment != "right")
        || (s.verticalPosition != "top" && s.verticalPosition != "center" && s.verticalPosition != "bottom")
        || (!canonical && (s.alignment != "center" || s.verticalPosition != "bottom" || s.smartHorizontal != "none"))
        || (s.allowBiting && !canonical)
        || (outlineLayers == 0 && (s.strokeWidth != 0 || (!canonical && s.latinStrokeWidth != 0)))
        || (outlineLayers > 0 && (s.strokeWidth < 0 || !std::isfinite(s.strokeWidth)
            || s.latinStrokeWidth < 0 || !std::isfinite(s.latinStrokeWidth)
            || (!canonical && s.strokeWidth != s.latinStrokeWidth)
            || ((s.strokeWidth > 0 || s.latinStrokeWidth > 0)
                && (!supportedOutline(s.beforeStrokePaint) || !supportedOutline(s.afterStrokePaint)))))
        || (outlineLayers < 2 && (s.stroke2Width != 0 || s.latinStroke2Width != 0))
        || (outlineLayers == 2 && (s.stroke2Width < 0 || !std::isfinite(s.stroke2Width)
            || !std::isfinite(s.latinStroke2Width) || s.latinStroke2Width < 0
            || (!canonical && s.stroke2Width != s.latinStroke2Width)
            || ((s.stroke2Width > 0 || s.latinStroke2Width > 0)
                && (!supportedOutline(s.beforeStroke2Paint) || !supportedOutline(s.afterStroke2Paint)))))
        || !supportedDecoration(false) || !supportedDecoration(true)
        || !supportedBodyFill(s.beforeFillPaint) || !supportedBodyFill(s.afterFillPaint)
        // Canonical fonts come exclusively from the validated layout resource
        // table. D2D compatibility hints may be absent on inherited role slots.
        || (!canonical && (s.fontHint.resourcePath.empty() || s.fontHint.syntheticBold || s.fontHint.syntheticItalic
        || s.fontHint.variable || s.fontAxis || s.latinFontAxis || !s.fontHint.axes.empty() || s.italic || s.latinItalic))
        || (!canonical && (s.fontHint.scale != 1.f || s.latinFontStretchPct != 100
        || s.latinFontSize.value_or(s.fontSize) != s.fontSize
        || (s.latinFontFamily && !s.latinFontFamily->empty() && *s.latinFontFamily != s.fontFamily)
        || (s.latinFontHint.present && s.latinFontHint != s.fontHint)
        || s.latinFontWeight.value_or(s.fontWeight) != s.fontWeight))
        || ((s.volumeEnabled || (s.litEnabled && s.litStyle == "volume"))
            && (!caps.volumeSignal || s.vertical))
        || (s.litEnabled && s.litStyle != "volume" && (!caps.customShapeSignal || s.vertical
            || (s.litAppearanceMode != "custom" && (!caps.decoratedShapeSignal
                || (s.litAppearanceMode != "auto" && s.litAppearanceMode != "role")))
            || (s.litStyle != "circle" && s.litStyle != "square" && s.litStyle != "rounded"
                && (s.litStyle != "image" || !caps.imageShapeSignal)
                && (!caps.vectorShapeSignal || (s.litStyle != "star" && s.litStyle != "note8"
                    && s.litStyle != "note16" && s.litStyle != "notepair"))))))
        throw BackendError(canonical ? "Skia 当前仅支持固定网格横排、实色填充与基础走字" :
            "Skia P04: unsupported style (requires single centered horizontal line, solid fills, static supplied font, no effects)");
}
}
bool supportsSkiaGlowPaint(const PaintStyle& paint, GlowPaintSupport support) {
    if (paint.mode == "solid" || paint.mode == "material") return true;
    if (paint.stops.empty() || support == GlowPaintSupport::Solid) return false;
    return paint.mode == "gradient_vertical"
        || (support == GlowPaintSupport::LineGradients && isGradientMode(paint.mode));
}

bool supportsSkiaShadowPaint(const PaintStyle& paint, bool gradients) {
    return supportsSkiaGlowPaint(paint, gradients ? GlowPaintSupport::LineGradients : GlowPaintSupport::Solid);
}

bool hasVisibleGradientStops(const PaintStyle& paint) {
    return isGradientMode(paint.mode) && supportsSkiaShadowPaint(paint, true)
        && std::ranges::any_of(paint.stops, [](const auto& stop) { return stop.color.alpha > 0; });
}

bool usesFadedUtopiaScanline(const TextLine& line, const TextStyle& style) {
    const auto fadeOrNone = [](const std::string& animation) { return animation == "fade" || animation == "none"; };
    return !style.vertical && !style.rightToLeft && !line.wipeReverse && !line.zoomPulseEnabled
        && line.scanlineEnabled && style.scanlineShape == "band"
        && style.scanlineMode != "role"
        && line.karaokeAnimation == "utopia" && !line.strokeFlashEnabled
        && fadeOrNone(line.entryAnimation) && fadeOrNone(line.exitAnimation)
        && (line.entryAnimation == "fade" || line.exitAnimation == "fade");
}

void validateSkiaScene(const RenderScene& scene, bool canonical, SkiaPaintCapabilities caps) {
    if ((!canonical && (scene.viewportScale != 1 || scene.viewportRotation != 0 || scene.viewportOffsetX != 0
            || scene.viewportOffsetY != 0 || !scene.charStyles.empty())) || (scene.lineBand.enabled && !caps.staticLineBand)
        || scene.exportCropHeight || !scene.exportBands.empty())
        throw BackendError("Skia P04: viewport, crop/bands, character styles and line backgrounds require later phases");
    for (const auto& style : scene.charStyles)
        supportedStyle(style, canonical, {.outlineLayers = caps.outlineLayers,
            .bodyGradients = caps.roleBodyPaints, .outlineGradients = caps.outlineGradients && caps.roleBodyPaints,
            .imageFills = caps.roleBodyPaints,
            .staticShadow = caps.roleStaticShadow, .staticGlow = caps.roleStaticGlow,
            .bodyShadowGradients = caps.roleShadowPaints, .bodyShadowImages = caps.roleShadowPaints,
            .glowPaints = caps.glowPaints});
    for (std::size_t index = 0; index < scene.lines.size(); ++index) {
        const auto& line = scene.lines[index];
        const auto& style = index < scene.lineStyles.size() ? scene.lineStyles[index] : scene.style;
        supportedStyle(style, canonical, caps);
        if (line.lane < 0 || line.lane >= style.laneCount || (!canonical && line.lane != 0)
            || !line.rubies.empty() || (!canonical && !line.bursts.empty()) || (!canonical && !line.placementWindows.empty())
            || line.fadeInMs || line.fadeOutMs
            || (!canonical && (line.entryAnimation != "none" || line.exitAnimation != "none"))
            || (line.karaokeAnimation != "none" && line.karaokeAnimation != "inherit"
                && !(canonical && (line.karaokeAnimation == "no_wipe" || line.karaokeAnimation == "utopia")))
            || (!canonical && (line.scanlineEnabled || line.strokeFlashEnabled || line.wipeReverse || line.zoomPulseEnabled))
            || line.staticOverlay || line.annotationBaselineY || line.displayWindows.size() != 1)
            throw BackendError("Skia P04: unsupported line animation/layout/annotation");
        if (line.displayWindows[0].fadeInMs > 0 || line.displayWindows[0].fadeOutMs > 0)
            throw BackendError("Skia P04: fading requires P07");
        for (const auto& ch : line.chars) {
            if ((!canonical && (ch.text.size() != 1 || ch.styleIndex >= 0 || ch.vectorGlyph || ch.bitmapGuide))
                || !ch.wipePoints.empty() || !ch.fallbackFamily.empty())
                throw BackendError("Skia P04: shaping, guide symbols, fallback fonts and custom wipe curves require later phases");
            if (ch.styleIndex < -1 || ch.styleIndex >= int(scene.charStyles.size()))
                throw BackendError("Skia 字符样式引用无效");
        }
    }
}

SkMatrix skiaViewport(const RenderScene& scene) {
    const auto& align = scene.viewportAlign;
    const auto anchor = [&align](const char* low, const char* high, int extent) {
        return align.find(low) != std::string::npos ? 0.f
            : align.find(high) != std::string::npos ? float(extent) : float(extent) * .5f;
    };
    const float x = anchor("left", "right", scene.width), y = anchor("top", "bottom", scene.height);
    SkMatrix viewport;
    viewport.setRotate(scene.viewportRotation, x, y);
    viewport.postScale(scene.viewportScale, scene.viewportScale, x, y);
    viewport.postTranslate(scene.viewportOffsetX, scene.viewportOffsetY);
    return viewport;
}

::subtitle::skia::StaticShadow skiaStaticShadow(const TextStyle& style) {
    const auto state = [&](bool after) {
        const auto& paint = after ? style.afterDecorPaint : style.beforeDecorPaint;
        const auto kind = style.decorationKindForState(after);
        auto state = ::subtitle::skia::ShadowState{kind == "shadow" || kind == "both",
            style.shadowOffsetXForState(after), style.shadowOffsetYForState(after),
            (paint.mode == "solid" || isMaterialMode(paint.mode)) ? argb(paint.color) : 0u};
        state.blur = after ? style.shadowBlur : style.shadowBeforeBlur;
        state.spread = after ? style.shadowSpread : style.shadowBeforeSpread;
        return state;
    };
    return {state(false), state(true), style.strokeWidth, style.stroke2Width};
}

::subtitle::skia::StaticGlow skiaStaticGlow(const TextStyle& style) {
    const auto state = [&](bool after) {
        const auto kind = style.decorationKindForState(after);
        if (kind != "glow" && kind != "both") return ::subtitle::skia::GlowState{};
        const auto& paint = after ? style.afterGlowPaint : style.beforeGlowPaint;
        const auto radius = after ? style.glowAfterRadius : style.glowBeforeRadius;
        return ::subtitle::skia::GlowState{int(std::lround(radius)), style.glowConcentrationForState(after), argb(paint.color),
                                           style.glowStrengthForState(after), bool(paint.color.linear)
                                               || std::ranges::any_of(paint.stops, [](const auto& stop) { return bool(stop.color.linear); })};
    };
    return {state(false), state(true), style.strokeWidth + style.stroke2Width};
}

::subtitle::skia::SubtitleInput skiaSceneInput(const RenderScene& scene) {
    validateSkiaScene(scene);
    ::subtitle::skia::SubtitleInput input{scene.width, scene.height, {}};
    for (std::size_t index = 0; index < scene.lines.size(); ++index) {
        const auto& line = scene.lines[index];
        const auto& style = index < scene.lineStyles.size() ? scene.lineStyles[index] : scene.style;
        ::subtitle::skia::SubtitleLine out;
        std::ifstream stream(fontPath(style.fontHint.resourcePath), std::ios::binary);
        out.fontBytes = {std::istreambuf_iterator<char>(stream), {}};
        if (out.fontBytes.empty()) throw BackendError("Skia P04: cannot read supplied font snapshot");
        out.fontSize = style.fontSize;
        out.letterSpacing = style.letterSpacing;
        out.spaceWidth = style.fontSize * style.spaceWidthPercent / 100;
        out.centerX = scene.width / 2.f + style.layoutOffsetX + style.laneOffsetX + style.centerOffsetX;
        out.bottomY = scene.height - style.bottomMargin + style.layoutOffsetY + style.centerOffsetY;
        out.beforeArgb = argb(style.beforeFillPaint.color);
        out.afterArgb = argb(style.afterFillPaint.color);
        out.visibleStartMs = line.displayWindows[0].startMs;
        out.visibleEndMs = line.displayWindows[0].endMs;
        for (const auto& ch : line.chars)
            out.cells.push_back({static_cast<std::uint32_t>(ch.text[0]), ch.startMs, ch.endMs});
        input.lines.push_back(std::move(out));
    }
    return input;
}
}
