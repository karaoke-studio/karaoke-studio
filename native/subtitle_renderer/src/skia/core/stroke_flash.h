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

// Follow gradient_path.hue_route's short arc, including its negative half-turn
// tie break. Keep value in float so a linear/HDR flash retains its peak.
inline SkColor4f strokeFlashTransition(SkColor base, SkColor4f target, float t) {
    if (t >= 1.f) return target;
    SkScalar start[3], end[3];
    SkColorToHSV(base, start);
    const float scale = std::max({1.f, target.fR, target.fG, target.fB});
    SkColorToHSV(SkColor4f{target.fR / scale, target.fG / scale, target.fB / scale, 1.f}.toSkColor(), end);
    if (start[1] == 0.f) start[0] = end[0];
    if (end[1] == 0.f) end[0] = start[0];
    const float delta = std::fmod(end[0] - start[0] + 540.f, 360.f) - 180.f;
    const SkScalar hsv[] = {std::fmod(start[0] + delta * t + 360.f, 360.f),
                            std::lerp(start[1], end[1], t), 1.f};
    auto result = SkColor4f::FromColor(SkHSVToColor(hsv));
    const float value = std::lerp(start[2], end[2] * scale, t);
    return {result.fR * value, result.fG * value, result.fB * value, target.fA};
}

template<class Cell>
inline void drawStrokeFlash(SkCanvas& canvas, const SkPath& body, int elapsedMs, float baseWidth,
                            float strength, const Cell& cell) {
    using namespace krok::subtitle::native::effects;
    if (strength <= 0 || baseWidth <= 0 || elapsedMs < 0 || elapsedMs >= kStrokeFlashMs || body.isEmpty()) return;
    float amount = 1.f - float(elapsedMs) / kStrokeFlashMs;
    SkPaint paint;
    const auto rgba = encodedColor(cell.strokeFlashColor);
    SkColor4f color{rgba[0], rgba[1], rgba[2], rgba[3]};
    if (cell.strokeFlashGradient) {
        constexpr int attackMs = 50;
        amount = elapsedMs < attackMs ? float(elapsedMs) / attackMs
                                      : float(kStrokeFlashMs - elapsedMs) / (kStrokeFlashMs - attackMs);
        amount = amount * amount * (3.f - 2.f * amount);
        if (amount == 0.f) return;
        color = strokeFlashTransition(cell.outline ? cell.outline->before : cell.before, color, amount);
    }
    color.fA *= kStrokeFlashAlpha * amount * strength;
    paint.setColor4f(color);
    paint.setAntiAlias(true);
    drawFixedOutline(canvas, body, paint, baseWidth * (1.f + kStrokeFlashWidthBoost * amount));
}
}
