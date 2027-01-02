#pragma once

#include "../../model/paint_types.h"
#include "include/core/SkImage.h"
#include "include/core/SkMatrix.h"
#include "include/core/SkPath.h"
#include "include/core/SkRect.h"
#include "include/core/SkRefCnt.h"
#include "include/core/SkShader.h"
#include <cstdint>
#include <optional>
#include <span>

namespace subtitle::skia {

enum class MaterialKind {
    None, Chrome, Iridescent, Halftone, Sparkle, InverseGrunge, LiquidGlass, FrostedGlass,
    CrumpledFoil, Satin, FlowingIce, LavaEmbers, WaterSurface
};

// Blurred glyph coverage in the material's local space: the glass bevel height.
// Built once per line or ruby group; frames only sample it.
struct GlassShape {
    sk_sp<SkImage> height;      // A8, blurred coverage
    SkMatrix imageToLocal;      // Image pixels -> local paint coordinates
    float sigma = 0.f;          // Bevel blur sigma, local px
    explicit operator bool() const { return bool(height); }
};

// Paths share the paint's local space; the bevel follows the tallest glyph.
GlassShape makeGlassShape(std::span<const SkPath* const> paths);

// Procedural time-driven SkSL material shader evaluated cleanly per frame inside
// existing fill/outline/ruby paint slots.
struct MaterialPaint {
    MaterialKind kind = MaterialKind::None;
    std::uint32_t baseColor = 0xFFFFFFFF;
    float speed = 0.4f;       // Normalized speed multiplier (0.0..2.0)
    float scale = 1.0f;       // Pattern density/scale (0.25..3.0)
    SkRect bounds = SkRect::MakeEmpty();
    float pixelScale = 1.f;   // Rendered pixels per 1080p texture pixel.
    GlassShape glass;         // Shared glyph height map for shaped materials.
    std::optional<std::uint32_t> spotColor; // Empty keeps inverse-grunge marks automatic.
    float size = 1.f;         // Inverse-grunge mark size; scale independently controls mark count.

    explicit operator bool() const { return kind != MaterialKind::None; }
    bool isGlass() const { return kind == MaterialKind::LiquidGlass || kind == MaterialKind::FrostedGlass; }
    bool usesShape() const { return isGlass() || kind == MaterialKind::FlowingIce || kind == MaterialKind::WaterSurface; }
    sk_sp<SkShader> shaderAt(int timeMs) const;
};

struct LineMaterialFills {
    MaterialPaint body[2], outline[2], outer[2];
};

MaterialPaint surfaceMaterial(const krok::subtitle::native::PaintStyle& paint, const SkRect& ink, float pixelScale);

} // namespace subtitle::skia
