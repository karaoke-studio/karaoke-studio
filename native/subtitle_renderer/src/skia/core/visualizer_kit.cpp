#include "visualizer_kit.h"
#include "post_filter.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkSamplingOptions.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkMaskFilter.h"
#include "include/effects/SkImageFilters.h"

#include <algorithm>
#include <array>
#include <optional>

namespace subtitle::skia::viz {

SkColor4f rgb(std::uint32_t value, float alpha) {
    return {float((value >> 16) & 0xff) / 255.f, float((value >> 8) & 0xff) / 255.f, float(value & 0xff) / 255.f,
            alpha};
}

SkColor4f withAlpha(SkColor4f color, float alpha) {
    color.fA = std::clamp(alpha, 0.f, 1.f);
    return color;
}

SkColor4f mix(SkColor4f a, SkColor4f b, float t) {
    return {a.fR + (b.fR - a.fR) * t, a.fG + (b.fG - a.fG) * t, a.fB + (b.fB - a.fB) * t, a.fA + (b.fA - a.fA) * t};
}

sk_sp<SkShader> radial(SkPoint center, float radius, std::initializer_list<SkColor4f> colors,
                       std::initializer_list<float> stops, const SkMatrix* local) {
    const std::vector<SkColor4f> c(colors);
    const std::vector<float> p(stops);
    const SkGradient gradient({c, p, SkTileMode::kClamp}, SkGradient::Interpolation{});
    return SkShaders::RadialGradient(center, std::max(radius, 1.f), gradient, local);
}

sk_sp<SkShader> linear(SkPoint from, SkPoint to, std::initializer_list<SkColor4f> colors,
                       std::initializer_list<float> stops) {
    const std::vector<SkColor4f> c(colors);
    const std::vector<float> p(stops);
    const SkGradient gradient({c, p, SkTileMode::kClamp}, SkGradient::Interpolation{});
    const SkPoint points[2] = {from, to};
    return SkShaders::LinearGradient(points, gradient);
}

float hash01(std::uint32_t index, std::uint32_t salt) {
    return krok::subtitle::native::effects::fxUnitHash(index, salt);
}

float smoothNoise(double t, std::uint32_t seed) {
    // Three incommensurate sines: smooth, never visibly periodic, cheap.
    const double a = double(hash01(seed, 0x51u)) * 6.2831853, b = double(hash01(seed, 0x52u)) * 6.2831853,
                 c = double(hash01(seed, 0x53u)) * 6.2831853;
    return float(.5 * std::sin(t + a) + .3 * std::sin(t * 1.731 + b) + .2 * std::sin(t * 2.417 + c));
}

SkPoint polar(SkPoint center, float radius, float angle) {
    return {center.x() + std::cos(angle) * radius, center.y() + std::sin(angle) * radius};
}

std::vector<float> displayHeights(const std::vector<float>& bands, int count, float scale, float intensity) {
    const int source = int(bands.size());
    // Always exactly `count` values: with more groups than bands, neighbouring groups share a band.
    count = std::max(count, 1);
    std::vector<float> grouped(static_cast<std::size_t>(count), 0.f);
    for (int index = 0; index < count; ++index) {
        const int first = index * source / count, last = std::max((index + 1) * source / count, first + 1);
        for (int band = first; band < last && band < source; ++band)
            grouped[std::size_t(index)] = std::max(grouped[std::size_t(index)], bands[std::size_t(band)]);
    }
    std::vector<float> out(static_cast<std::size_t>(count));
    for (int i = 0; i < count; ++i) {
        const float left = grouped[std::size_t(std::max(i - 1, 0))];
        const float right = grouped[std::size_t(std::min(i + 1, count - 1))];
        const float v = std::clamp(.2f * left + .6f * grouped[std::size_t(i)] + .2f * right, 0.f, 1.f);
        out[std::size_t(i)] = scale * intensity * std::pow(v, 1.6f);
    }
    return out;
}

double motionClock(int tMs, const VisualizerFrame& frame, float drive) {
    return double(tMs) / 1000.0 + double(drive) * frame.levelIntegral;
}

void drawNeon(SkCanvas& canvas, const SkPath& outline, const SkPath* fill, const NeonColors& colors, float unit,
              float alpha, float flash, float glowScale) {
    SkPaint paint;
    paint.setAntiAlias(true);
    if (fill) {
        paint.setStyle(SkPaint::kFill_Style);
        paint.setColor4f(withAlpha(colors.fill, alpha * (.10f + .12f * flash)));
        paint.setBlendMode(SkBlendMode::kPlus);
        canvas.drawPath(*fill, paint);
    }
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeJoin(SkPaint::kRound_Join);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setBlendMode(SkBlendMode::kPlus);
    const float g = std::max(glowScale, 0.f);
    const std::array<std::array<float, 3>, 2> passes{
        {{5.f * unit * g, 10.f * unit * g, .45f}, {2.5f * unit * g, 3.f * unit * g, .55f}}};
    if (g > 0.f) {
        for (const auto& [strokeWidth, sigma, strength] : passes) {
            paint.setStrokeWidth(strokeWidth);
            paint.setColor4f(withAlpha(colors.glow, alpha * strength * (1.f + .5f * flash)));
            paint.setImageFilter(SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr));
            canvas.drawPath(outline, paint);
        }
    }
    paint.setImageFilter(nullptr);
    paint.setBlendMode(SkBlendMode::kSrcOver);
    paint.setStrokeWidth(std::max(1.7f * unit, .75f));
    paint.setColor4f(withAlpha(mix(colors.core, SkColor4f{1, 1, 1, 1}, .3f * flash), alpha * (.85f + .15f * flash)));
    canvas.drawPath(outline, paint);
}

SkMatrix cameraMatrix(int tMs, const VisualizerFrame& frame, SkPoint center, float unit, float zoomAmount,
                      float shakeAmount, float swayDegrees) {
    const float kick = std::clamp(frame.pulse, 0.f, 1.f);
    const double seconds = double(tMs) / 1000.0;
    const float shake = shakeAmount * unit * kick * kick;
    const float dx = smoothNoise(seconds * 23.0, 11u) * shake + smoothNoise(seconds * .17, 12u) * 5.f * unit;
    const float dy = smoothNoise(seconds * 21.0, 13u) * shake + smoothNoise(seconds * .13, 14u) * 4.f * unit;
    const float degrees = swayDegrees * smoothNoise(seconds * .11, 15u) + .35f * smoothNoise(seconds * 19.0, 16u) * kick;
    const float zoom = 1.f + zoomAmount * kick;
    SkMatrix matrix = SkMatrix::Translate(center.x() + dx, center.y() + dy);
    matrix.preRotate(degrees);
    matrix.preScale(zoom, zoom);
    matrix.preTranslate(-center.x(), -center.y());
    return matrix;
}

void drawStarFlare(SkCanvas& canvas, SkPoint center, SkColor4f tint, float unit, float strength, int tMs, float size) {
    strength = std::clamp(strength, 0.f, 1.5f);
    if (strength <= .002f) return;
    const SkColor4f white{1, 1, 1, 1};
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    // Wide, faint halo first, then the hot core.
    const float halo = 330.f * unit * size;
    paint.setShader(radial(center, halo, {withAlpha(tint, .20f * strength), withAlpha(tint, .06f * strength),
                                          withAlpha(tint, 0.f)},
                           {0.f, .35f, 1.f}));
    canvas.drawCircle(center, halo, paint);
    const float core = 64.f * unit * size;
    paint.setShader(radial(center, core, {withAlpha(white, .85f * strength), withAlpha(tint, .45f * strength),
                                          withAlpha(tint, 0.f)},
                           {0.f, .3f, 1.f}));
    canvas.drawCircle(center, core, paint);
    // Anamorphic streak: a radial gradient squashed vertically.
    const float streak = 620.f * unit * size;
    SkMatrix squash;
    squash.setScale(1.f, .028f, center.x(), center.y());
    paint.setShader(radial(center, streak, {withAlpha(white, .55f * strength), withAlpha(tint, .22f * strength),
                                            withAlpha(tint, 0.f)},
                           {0.f, .25f, 1.f}, &squash));
    canvas.drawRect(SkRect::MakeLTRB(center.x() - streak, center.y() - streak * .03f, center.x() + streak,
                                     center.y() + streak * .03f),
                    paint);
    // Star rays: long and short alternate, the two sets turning opposite ways.
    const float turn = float(tMs) * .00002f;
    constexpr int kRays = 12;
    for (int ray = 0; ray < kRays; ++ray) {
        const bool longRay = ray % 2 == 0;
        const float angle = float(ray) / float(kRays) * 2.f * kPi + (longRay ? turn : -turn * 1.6f);
        const float length = (longRay ? 430.f : 200.f) * unit * size * (.65f + .35f * std::min(strength, 1.f));
        const float half = (longRay ? 2.2f : 1.4f) * unit * size;
        const SkPoint normal{-std::sin(angle) * half, std::cos(angle) * half};
        SkPathBuilder spike;
        spike.moveTo(center.x() + normal.x(), center.y() + normal.y());
        spike.lineTo(polar(center, length, angle));
        spike.lineTo(center.x() - normal.x(), center.y() - normal.y());
        spike.close();
        paint.setShader(radial(center, length, {withAlpha(white, .45f * strength), withAlpha(tint, .18f * strength),
                                                withAlpha(tint, 0.f)},
                               {0.f, .3f, 1.f}));
        canvas.drawPath(spike.detach(), paint);
    }
    // A thin halo ring, the classic lens artefact.
    paint.setShader(nullptr);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeWidth(5.f * unit * size);
    paint.setColor4f(withAlpha(tint, .045f * strength));
    paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 3.f * unit));
    canvas.drawCircle(center, 175.f * unit * size, paint);
}

void drawCover(SkCanvas& canvas, const SkImage& image, SkPoint center, float radius, float alpha) {
    if (radius <= 1.f || alpha <= 0.f) return;
    SkAutoCanvasRestore restore(&canvas, true);
    SkPathBuilder circle;
    circle.addCircle(center.x(), center.y(), radius);
    canvas.clipPath(circle.detach(), true);
    // Cover fit: the shorter side spans the diameter, the longer one is cropped evenly.
    const float side = float(std::min(image.width(), image.height()));
    const SkRect source = SkRect::MakeXYWH((float(image.width()) - side) * .5f, (float(image.height()) - side) * .5f,
                                           side, side);
    const SkRect target = SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius,
                                           center.y() + radius);
    SkPaint paint;
    paint.setAlphaf(std::clamp(alpha, 0.f, 1.f));
    canvas.drawImageRect(&image, source, target, SkSamplingOptions(SkFilterMode::kLinear, SkMipmapMode::kLinear),
                         &paint, SkCanvas::kFast_SrcRectConstraint);
    SkPaint shade;
    shade.setShader(radial(center, radius, {SkColor4f{0, 0, 0, 0}, SkColor4f{0, 0, 0, 0},
                                            SkColor4f{0, 0, 0, .45f * alpha}},
                           {0.f, .7f, 1.f}));
    canvas.drawCircle(center, radius, shade);
}

float progressAt(const AudioVisualizer& visualizer, int tMs) {
    const int span = visualizer.endMs - visualizer.startMs;
    if (span <= 0) return 0.f;
    return std::clamp(float(tMs - visualizer.startMs) / float(span), 0.f, 1.f);
}

void drawProgressBar(SkCanvas& canvas, float progress, float left, float right, float y, SkColor4f track,
                     SkColor4f fill, float unit, float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeWidth(std::max(2.f * unit, 1.f));
    paint.setColor4f(withAlpha(track, alpha * .22f));
    canvas.drawLine(left, y, right, y, paint);
    const float head = left + (right - left) * std::clamp(progress, 0.f, 1.f);
    if (head > left) {
        paint.setBlendMode(SkBlendMode::kPlus);
        paint.setStrokeWidth(6.f * unit);
        paint.setColor4f(withAlpha(fill, alpha * .35f));
        paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 4.f * unit));
        canvas.drawLine(left, y, head, y, paint);
        paint.setMaskFilter(nullptr);
        paint.setBlendMode(SkBlendMode::kSrcOver);
        paint.setStrokeWidth(std::max(2.f * unit, 1.f));
        paint.setColor4f(withAlpha(mix(fill, SkColor4f{1, 1, 1, 1}, .4f), alpha * .95f));
        canvas.drawLine(left, y, head, y, paint);
    }
    SkPaint dot;
    dot.setAntiAlias(true);
    dot.setBlendMode(SkBlendMode::kPlus);
    dot.setShader(radial({head, y}, 12.f * unit, {withAlpha(SkColor4f{1, 1, 1, 1}, alpha * .9f), withAlpha(fill, alpha * .4f),
                                                 withAlpha(fill, 0.f)},
                         {0.f, .35f, 1.f}));
    canvas.drawCircle(head, y, 12.f * unit, dot);
}

void drawProgressArc(SkCanvas& canvas, float progress, SkPoint center, float radius, SkColor4f track, SkColor4f fill,
                     float unit, float alpha) {
    const SkRect oval = SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius,
                                         center.y() + radius);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeWidth(std::max(3.f * unit, 1.f));
    paint.setColor4f(withAlpha(track, alpha * .18f));
    canvas.drawCircle(center, radius, paint);
    const float sweep = 360.f * std::clamp(progress, 0.f, 1.f);
    if (sweep <= 0.f) return;
    paint.setColor4f(withAlpha(fill, alpha * .95f));
    canvas.drawArc(oval, -90.f, sweep, false, paint);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeWidth(7.f * unit);
    paint.setColor4f(withAlpha(fill, alpha * .3f));
    paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 4.f * unit));
    canvas.drawArc(oval, -90.f, sweep, false, paint);
}

struct LensLayer::Impl {
    std::optional<PostFilterLayer> layer;
};

LensLayer::LensLayer(SkCanvas& canvas, int tMs, SkPoint center, float unit, float chromatic, float flare) {
    // The post filters never scale below a quarter of 1080p; scale the strength instead so
    // small canvases (thumbnails) keep the same proportions.
    const float below = std::min(unit / .25f, 1.f);
    chromatic *= below;
    flare *= below;
    PostFilterChain chain;
    if (chromatic > 0.f) {
        PostFilter filter;
        filter.kind = PostFilterKind::Chromatic;
        filter.strength = std::clamp(chromatic, 0.f, 1.f);
        filter.param = 0.f; // horizontal split
        filter.layoutScale = unit;
        chain.filters.push_back(filter);
    }
    if (flare > 0.f) {
        PostFilter filter;
        filter.kind = PostFilterKind::AnamorphicFlare;
        filter.strength = std::clamp(flare, 0.f, 1.f);
        filter.param = .55f;
        filter.layoutScale = unit;
        chain.filters.push_back(filter);
    }
    auto filter = chain.imageFilter(tMs, 0, 0, center);
    if (!filter) return;
    impl_ = new Impl;
    impl_->layer.emplace(canvas, std::move(filter), chain.extraReach());
}

void LensLayer::finish() {
    if (impl_ && impl_->layer) impl_->layer->finish();
}

LensLayer::~LensLayer() {
    delete impl_; // an unfinished layer restores its canvas unfiltered
}

} // namespace subtitle::skia::viz
