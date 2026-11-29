#pragma once

#include "../../model/paint_types.h"
#include "include/core/SkRect.h"
#include "include/core/SkRefCnt.h"
#include "include/core/SkShader.h"
#include <cstdint>

namespace subtitle::skia {

enum class MaterialKind { None, Chrome, Iridescent, Halftone, Sparkle };

// Procedural time-driven SkSL material shader evaluated cleanly per frame inside
// existing fill/outline/ruby paint slots.
struct MaterialPaint {
    MaterialKind kind = MaterialKind::None;
    std::uint32_t baseColor = 0xFFFFFFFF;
    float speed = 0.4f;       // Normalized speed multiplier (0.0..2.0)
    float scale = 1.0f;       // Pattern density/scale (0.25..3.0)
    SkRect bounds = SkRect::MakeEmpty();
    float layoutScale = 1.f;  // Output height / 1080

    explicit operator bool() const { return kind != MaterialKind::None; }
    sk_sp<SkShader> shaderAt(int timeMs) const;
};

struct LineMaterialFills {
    MaterialPaint body[2], outline[2], outer[2];
};

MaterialPaint surfaceMaterial(const krok::subtitle::native::PaintStyle& paint, const SkRect& ink, float layoutScale);

} // namespace subtitle::skia
