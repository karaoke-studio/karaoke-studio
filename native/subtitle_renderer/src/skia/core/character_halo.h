#pragma once

#include "character_transform.h"
#include "solid_outline.h"
#include "../../effects/effect_constants.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"

namespace subtitle::skia {
// Glow uses offset silhouettes, stretch uses concentric strokes. Share the
// pass spacing and falloff between glyph outlines and bitmap alpha masks.
template<class Draw>
void forEachCharacterHaloPass(const CharacterTransformState& state, float fontPx, float alphaScale, Draw draw) {
    if (alphaScale <= 0 || state.glowAlpha <= 0 || state.glowRadiusEm <= 0) return;
    using namespace krok::subtitle::native::effects;
    const float radius = state.glowRadiusEm * std::max(fontPx, 1.f);
    if (state.glowEcho) {
        float decay = 1.f;
        for (int index = 1; index <= kGlowEchoCopies; ++index) {
            decay *= kGlowEchoDecay;
            const float offset = radius * kGlowEchoPitchEm * float(index);
            if (offset < .5f) continue;
            const float alpha = state.glowAlpha * decay * alphaScale;
            if (alpha <= .008f) break;
            draw(offset, 0.f, std::clamp(alpha, 0.f, 1.f));
            draw(-offset, 0.f, std::clamp(alpha, 0.f, 1.f));
        }
        return;
    }
    for (const auto& stroke : kGlowHaloStrokes) {
        const float width = radius * stroke.widthEm;
        if (width < .5f) continue;
        draw(0.f, width, std::clamp(state.opacity * state.glowAlpha * stroke.strength * alphaScale, 0.f, 1.f));
    }
}

inline void drawCharacterHalo(SkCanvas& canvas, const SkPath& path,
                              const CharacterTransformState& state, float fontPx, float alphaScale = 1.f) {
    if (path.isEmpty()) return;
    SkPaint paint;
    paint.setColor(SK_ColorWHITE);
    paint.setAntiAlias(true);
    forEachCharacterHaloPass(state, fontPx, alphaScale, [&](float offset, float width, float alpha) {
        paint.setAlphaf(alpha);
        if (width > 0) {
            drawFixedOutline(canvas, path, paint, width);
        } else {
            SkAutoCanvasRestore restore(&canvas, true);
            canvas.translate(offset, 0);
            canvas.drawPath(path, paint);
        }
    });
}
}
