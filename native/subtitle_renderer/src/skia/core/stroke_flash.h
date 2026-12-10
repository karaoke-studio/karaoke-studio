#pragma once

#include "solid_outline.h"
#include "../../model/paint_types.h"
#include "../../effects/effect_constants.h"
#include "include/core/SkPaint.h"
#include <algorithm>

namespace subtitle::skia {
inline float strokeFlashBaseWidth(float fontPx, float outlinePx) {
    return std::max(outlinePx, std::max(fontPx, 1.f) * krok::subtitle::native::effects::kStrokeFlashMinWidthEm);
}

// Sample the last flash window in glyph coordinates. Positions are ordered in
// singing direction so the same shader handles horizontal, RTL and vertical text.
struct SungFlashSweep {
    std::array<float, 5> edges{};
    float oldest = 0, newest = 0;
    float direction = 1;
    bool vertical = false;
    void apply(SkPaint&, const krok::subtitle::native::RgbaColor&, float strength) const;
};

template<class Cell, class Front>
SungFlashSweep sungFlashSweep(const Cell& cell, int now, int start, int end,
                              bool vertical, bool reverse, bool instant, Front front) {
    constexpr int duration = krok::subtitle::native::effects::kStrokeFlashMs;
    SungFlashSweep sweep;
    if (!cell.strokeFlashGradient || cell.strokeFlashWidth <= 0 || cell.strokeFlashStrength <= 0
        || now < start || now >= end + duration) return sweep;
    const int first = instant ? end : std::max(start, now - duration);
    const int last = std::min(now, end);
    if (first > last) return sweep;
    sweep.oldest = 1.f - float(now - first) / duration;
    sweep.newest = 1.f - float(now - last) / duration;
    sweep.direction = reverse ? -1.f : 1.f;
    sweep.vertical = vertical;
    if (first < last) {
        for (int i = 0; i < 5; ++i)
            sweep.edges[i] = sweep.direction * front(first + (last - first) * i / 4);
    }
    return sweep;
}

template<class Cell>
inline void drawStrokeFlash(SkCanvas& canvas, const SkPath& body, int elapsedMs, float baseWidth,
                            float strength, const Cell& cell) {
    using namespace krok::subtitle::native::effects;
    if (cell.strokeFlashGradient || strength <= 0 || baseWidth <= 0 || elapsedMs < 0 || elapsedMs >= kStrokeFlashMs || body.isEmpty()) return;
    const float amount = 1.f - float(elapsedMs) / kStrokeFlashMs;
    SkPaint paint;
    const auto rgba = encodedColor(cell.strokeFlashColor);
    SkColor4f color{rgba[0], rgba[1], rgba[2], rgba[3]};
    color.fA *= kStrokeFlashAlpha * amount * strength;
    paint.setColor4f(color);
    paint.setAntiAlias(true);
    drawFixedOutline(canvas, body, paint, baseWidth * (1.f + kStrokeFlashWidthBoost * amount));
}
}
