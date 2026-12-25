#include "visual_exit.h"

#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/effects/SkGradient.h"
#include <algorithm>
#include <cmath>

namespace subtitle::skia {
namespace {
// Pulse timing follows line progress. All distances scale with the font size.
constexpr float echoDelay = .24f, echoStrength = .65f;
constexpr float ringAttack = .07f, ringFadeStart = .39f;
constexpr float alongPadding = .48f, crossPadding = .21f, glowRadius = .52f;
constexpr float swingFrequency = 15.f, swingDamping = 4.f, settleStart = .74f;
constexpr float swingHeight = .11f, swingDegrees = 1.7f;
constexpr float textFadeStart = .08f, textFadeEnd = .93f;

struct RingStroke {
    float width;
    SkColor color;
};
constexpr RingStroke strokes[] = {{.135f, 0xffff991d}, {.055f, 0xffff991d}, {.015f, 0xffffefbb}};

float ramp(float a, float b, float x) {
    const float u = std::clamp((x - a) / (b - a), 0.f, 1.f);
    return u * u * (3.f - 2.f * u);
}

void light(SkCanvas& canvas, SkPoint center, float radius, float opacity) {
    const SkColor4f colors[] = {{1.f, .96f, .77f, .94f}, {1.f, .66f, .21f, .31f}, {1.f, .38f, .08f, 0.f}};
    const float stops[] = {0.f, .29f, 1.f};
    SkPaint paint;
    paint.setShader(SkShaders::RadialGradient(center, radius,
        SkGradient({colors, stops, SkTileMode::kClamp}, SkGradient::Interpolation{})));
    paint.setAlphaf(opacity);
    canvas.drawCircle(center, radius, paint);
}

void drawRing(SkCanvas& canvas, float reach, float across, float em, float phase, float strength) {
    const float alpha = ramp(0.f, ringAttack, phase) * (1.f - ramp(ringFadeStart, 1.f, phase)) * strength;
    if (alpha <= 0.f) return;
    const float u = 1.f - (1.f - phase) * (1.f - phase);
    const float w = reach * u, h = across * std::sqrt(u);
    const auto oval = SkRect::MakeLTRB(-w, -h, w, h);
    SkPaint ring;
    ring.setAntiAlias(true);
    ring.setStyle(SkPaint::kStroke_Style);
    for (const auto& stroke : strokes) {
        ring.setStrokeWidth(em * stroke.width);
        ring.setColor(stroke.color);
        ring.setAlphaf(alpha * (.012f / stroke.width));
        canvas.drawOval(oval, ring);
    }
    for (float side : {-w, w}) light(canvas, {side, 0.f}, glowRadius * em, alpha);
}

void drawPulses(SkCanvas& canvas, const SkRect& ink, float em, bool vertical, float t) {
    SkAutoCanvasRestore rings(&canvas, true);
    canvas.translate(ink.centerX(), ink.centerY());
    if (vertical) canvas.rotate(90.f);
    const float reach = .5f * (vertical ? ink.height() : ink.width()) + alongPadding * em;
    const float across = .5f * (vertical ? ink.width() : ink.height()) + crossPadding * em;
    const float echo = std::clamp((t - echoDelay) / (1.f - echoDelay), 0.f, 1.f);
    drawRing(canvas, reach, across, em, std::clamp(t, 0.f, 1.f), 1.f);
    drawRing(canvas, reach, across, em, echo, echoStrength);
}
}

void VisualExit::drawBellEcho(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                              float progress, float em, bool vertical) const {
    const float t = entering ? 1.f - progress : progress;
    drawPulses(canvas, ink, em, vertical, t);

    SkAutoCanvasRestore pose(&canvas, true);
    const float swing = std::sin(swingFrequency * t) * std::exp(-swingDamping * t) * (1.f - ramp(settleStart, 1.f, t));
    canvas.translate(ink.centerX(), ink.centerY() + swingHeight * em * swing);
    canvas.rotate(swingDegrees * swing);
    SkPaint text;
    text.setAlphaf(1.f - ramp(textFadeStart, textFadeEnd, progress));
    const auto gold = SkColorSetARGB(unsigned(200.f * std::abs(swing)), 255, 211, 117);
    text.setColorFilter(SkColorFilters::Blend(gold, SkBlendMode::kSrcATop));
    canvas.drawImage(&source, -ink.centerX(), -ink.centerY(), SkSamplingOptions(SkFilterMode::kLinear), &text);
}
} // namespace subtitle::skia
