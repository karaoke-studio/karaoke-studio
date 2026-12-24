#pragma once

#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"

namespace subtitle::skia::backdrop {

inline SkPaint ink(SkColor4f color, float width = 0.f) {
    SkPaint p;
    p.setAntiAlias(true);
    p.setColor4f(color);
    if (width > 0) {
        p.setStyle(SkPaint::kStroke_Style);
        p.setStrokeCap(SkPaint::kRound_Cap);
        p.setStrokeWidth(width);
    }
    return p;
}

inline SkPaint wash(sk_sp<SkShader> shader) {
    SkPaint p;
    p.setAntiAlias(true);
    p.setShader(std::move(shader));
    return p;
}

inline void glow(SkCanvas& c, float x, float y, float r, SkColor4f color) {
    c.drawCircle(x, y, r, wash(viz::radial({x, y}, r, {color, viz::withAlpha(color, 0)}, {0, 1})));
}

void drawScenery(SkCanvas& canvas, BackgroundMotion::Scenery scenery, float width, float height);

} // namespace subtitle::skia::backdrop
