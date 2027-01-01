#include "scanline_shape.h"

#include "../../effects/scanline_column.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkBitmap.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorSpace.h"
#include "include/core/SkImage.h"
#include "include/core/SkM44.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkPixmap.h"
#include "include/core/SkRRect.h"
#include "include/effects/SkGradient.h"
#include "include/effects/SkImageFilters.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
namespace {
using krok::subtitle::native::RgbaColor;
constexpr float innerLightening = .55f;

float smooth(float value) {
    const float v = std::clamp(value, 0.f, 1.f);
    return v * v * (3.f - 2.f * v);
}

RgbaColor lighten(const RgbaColor& color, float amount) {
    const auto mix = [amount](std::uint8_t channel) {
        const float unit = float(channel) / 255.f;
        return std::uint8_t(std::lround(std::clamp(unit + (1.f - unit) * amount, 0.f, 1.f) * 255.f));
    };
    return {mix(color.red), mix(color.green), mix(color.blue), color.alpha};
}

SkColor4f opaque(const RgbaColor& color, float alpha) {
    return {color.red / 255.f, color.green / 255.f, color.blue / 255.f, alpha};
}

// The flame column: the shared 72x108 premultiplied raster stretched with linear filtering.
void drawFlame(SkCanvas& canvas, const ScanlineShape& shape, int timeMs, float front, const SkRect& ink,
               float targetTop, bool hasTarget, float opacity) {
    const float lineHeight = std::max(ink.height(), 1.f);
    const float width = std::max(shape.bandWidth * 4.f, lineHeight * .70f);
    const float baseHeight = std::max(lineHeight * 1.65f, width * 2.7f);
    float height = baseHeight;
    float top = ink.centerY() - height * .5f - height * .12f;
    const float bottom = top + height;
    if (hasTarget && targetTop < top) {
        top = targetTop;
        height = std::max(bottom - top, baseHeight);
    }
    const float left = front - width * .5f;
    constexpr unsigned kWidth = 72, kHeight = 108;
    const float inkWidth = std::max(ink.width(), 1.f);
    const auto pixels = krok::subtitle::native::effects::scanlineColumnPixels(
        "flame", shape.outer, shape.inner, shape.core, nullptr, timeMs, kWidth, kHeight,
        (left - ink.left()) / inkWidth, width / inkWidth);
    if (pixels.empty()) return;
    const auto info = SkImageInfo::Make(kWidth, kHeight, kBGRA_8888_SkColorType, kPremul_SkAlphaType);
    const auto image = SkImages::RasterFromPixmapCopy(SkPixmap(info, pixels.data(), kWidth * 4));
    if (!image) return;
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setAlphaf(opacity);
    canvas.drawImageRect(image, SkRect::MakeIWH(kWidth, kHeight), SkRect::MakeLTRB(left, top, left + width, top + height),
                         SkSamplingOptions(SkFilterMode::kLinear), &paint, SkCanvas::kStrict_SrcRectConstraint);
}

// Rising bubbles around a soft pillar: even bubbles behind it, odd in front.
void drawBubbles(SkCanvas& canvas, const ScanlineShape& shape, int timeMs, float front, const SkRect& ink,
                 float targetTop, bool hasTarget, float opacity) {
    using krok::subtitle::native::effects::fxUnitHash;
    const float t = float(timeMs) / 1000.f;
    const float fontPx = std::max(shape.fontPx, 1.f);
    const float lineHeight = std::max(ink.height(), 1.f);
    const float bottom = ink.bottom() + lineHeight * .01f;
    float rise = lineHeight * 1.55f;
    const float spread = std::max(lineHeight * .24f, fontPx * .22f);
    float pillarHeight = lineHeight * 1.65f;
    float pillarTop = ink.centerY() - pillarHeight * .5f - pillarHeight * .12f;
    const float pillarBottom = pillarTop + pillarHeight;
    if (hasTarget && targetTop < pillarTop) {
        pillarTop = targetTop;
        pillarHeight = std::max(pillarBottom - pillarTop, lineHeight * 1.65f);
    }
    rise = std::max(rise, bottom - pillarTop + fontPx * .10f);
    const float pillarWidth = std::max(fontPx * .42f, lineHeight * .22f);
    SkPaint paint;
    paint.setAntiAlias(true);
    const auto bubble = [&](int i, bool inFront) {
        const auto index = std::uint32_t(i);
        const float phase = fxUnitHash(index, 601u);
        const float speed = .80f + .50f * fxUnitHash(index, 602u);
        const float cycle = std::fmod(phase + t * speed, 1.f);
        const float fade = std::min(cycle / .08f, 1.f) * std::min((1.f - cycle) / .20f, 1.f);
        if (fade <= 0.f) return;
        const float x = front + (fxUnitHash(index, 603u) - .5f) * spread * 2.f
            + std::sin(t * 2.6f + phase * 6.2831853f) * fontPx * .045f;
        const float y = bottom - cycle * rise;
        const float size = fontPx * (.060f + .060f * fxUnitHash(index, 604u)) * (.65f + .45f * cycle)
            * (inFront ? 1.f : .88f);
        if (size <= .5f) return;
        const float alpha = std::clamp(opacity * fade * (inFront ? 1.f : .58f), 0.f, 1.f);
        paint.setStyle(SkPaint::kFill_Style);
        paint.setColor4f(opaque(shape.outer, alpha * .27f));
        canvas.drawCircle(x, y, size, paint);
        paint.setStyle(SkPaint::kStroke_Style);
        paint.setStrokeWidth(std::max(.8f, size * .10f));
        paint.setColor4f(opaque(lighten(shape.outer, .30f), alpha));
        canvas.drawCircle(x, y, size, paint);
        paint.setStyle(SkPaint::kFill_Style);
        paint.setColor4f(opaque(lighten(shape.outer, .60f), alpha));
        canvas.drawCircle(x - size * .32f, y - size * .32f, size * .18f, paint);
    };
    const auto pillar = [&] {
        const SkColor4f colors[5] = {opaque(shape.outer, 0.f), opaque(shape.outer, .18f), opaque(shape.outer, .50f),
                                     opaque(shape.outer, .18f), opaque(shape.outer, 0.f)};
        const float positions[5] = {0.f, .14f, .50f, .86f, 1.f};
        const SkPoint points[2] = {{front, pillarTop}, {front, pillarTop + pillarHeight}};
        const SkGradient gradient({colors, positions, SkTileMode::kClamp}, SkGradient::Interpolation{});
        SkPaint fill;
        fill.setAntiAlias(true);
        fill.setShader(SkShaders::LinearGradient(points, gradient));
        const float opacities[3] = {.35f, .55f, .45f}, scales[3] = {1.f, .58f, .24f};
        const float pulse = .90f + .10f * std::sin(t * 3.2f);
        for (int layer = 0; layer < 3; ++layer) {
            const float width = std::max(pillarWidth * scales[layer] * pulse, 2.f);
            fill.setAlphaf(std::clamp(opacity * opacities[layer], 0.f, 1.f));
            const auto rect = SkRect::MakeLTRB(front - width * .5f, pillarTop, front + width * .5f,
                                               pillarTop + pillarHeight);
            canvas.drawRRect(SkRRect::MakeRectXY(rect, width * .5f, width * .5f), fill);
        }
    };
    for (int i = 0; i < 18; i += 2) bubble(i, false);
    pillar();
    for (int i = 1; i < 18; i += 2) bubble(i, true);
}
}

sk_sp<SkImageFilter> energyPulseFilter(std::span<const float> fronts, float halfWidth, const SkRect& ink, bool vertical) {
    // 平滑波峰在带宽外严格回到原图；用逆向采样一并保留笔画的颜色和覆盖率。
    static const auto compiled = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader u_content;
        uniform float2 u_axis;
        uniform float4 u_fronts;
        uniform float u_center;
        uniform float u_radius;
        uniform float u_maxCross;
        half4 main(float2 p) {
            float4 d = abs(float4(dot(p, u_axis)) - u_fronts);
            float nearest = min(min(d.x, d.y), min(d.z, d.w));
            float v = clamp(1.0 - nearest / u_radius, 0.0, 1.0);
            float swell = 0.30 * v * v * (3.0 - 2.0 * v);
            float2 crossAxis = u_axis.yx;
            float crossOffset = clamp(dot(p, crossAxis) - u_center, -u_maxCross, u_maxCross);
            half4 ink = u_content.eval(p - crossAxis * (crossOffset * swell / (1.0 + swell)));
            ink.rgb += (ink.a - ink.rgb) * half(0.16 * v * v);
            return ink;
        }
    )"));
    if (!compiled.effect) throw std::runtime_error(compiled.errorText.c_str());
    const float thickness = vertical ? ink.width() : ink.height();
    const float maxCross = std::max(1.f, thickness * .7f);
    SkRuntimeShaderBuilder builder(compiled.effect);
    builder.uniform("u_axis") = vertical ? SkV2{0.f, 1.f} : SkV2{1.f, 0.f};
    builder.uniform("u_center") = vertical ? ink.centerX() : ink.centerY();
    builder.uniform("u_radius") = std::max({1.f, halfWidth * 2.f, thickness * .24f});
    builder.uniform("u_maxCross") = maxCross;
    // One pass for up to four simultaneous waves. Nearby waves share the
    // nearest peak instead of adding their displacements.
    sk_sp<SkImageFilter> filter;
    while (!fronts.empty()) {
        const auto count = std::min<std::size_t>(fronts.size(), 4);
        SkV4 peaks;
        for (std::size_t i = 0; i < 4; ++i) peaks[i] = fronts[std::min(i, count - 1)];
        builder.uniform("u_fronts") = peaks;
        filter = SkImageFilters::RuntimeShader(builder, std::ceil(maxCross * .30f) + 1.f, "u_content", std::move(filter));
        fronts = fronts.subspan(count);
    }
    return filter;
}

ScanlineShape ScanlineShape::make(const std::string& name, RgbaColor base, float bandWidth, float fontPx,
                                  int displayStart, int displayEnd, int lastCharEnd) {
    ScanlineShape shape;
    shape.kind = name == "flame" ? Kind::Flame : name == "bubble" ? Kind::Bubble
        : name == "guiding_star" ? Kind::GuidingStar
        : name == "image" ? Kind::Image : Kind::None;
    if (!shape) return shape;
    const bool flame = shape.kind == Kind::Flame;
    // The `color` mode palette: base, then a lighter inner and core.
    shape.outer = base;
    shape.inner = lighten(base, flame ? .40f : innerLightening);
    shape.core = flame ? lighten(base, .80f) : RgbaColor{255, 255, 255, 255};
    shape.bandWidth = bandWidth;
    shape.fontPx = fontPx;
    shape.displayStart = displayStart;
    shape.displayEnd = displayEnd;
    shape.lastCharEnd = lastCharEnd;
    return shape;
}

float ScanlineShape::fadeAt(int timeMs) const {
    if (!*this || displayEnd <= displayStart) return 1.f;
    const float fadeIn = smooth((float(timeMs) - displayStart) / 160.f);
    const int fadeOutStart = std::max(lastCharEnd, displayEnd - 220);
    float fadeOut = 1.f;
    if (fadeOutStart < displayEnd && timeMs > fadeOutStart)
        fadeOut = smooth((displayEnd - float(timeMs)) / float(std::max(displayEnd - fadeOutStart, 1)));
    return std::min(fadeIn, fadeOut);
}

namespace {
constexpr float minStarRadiusEm = .11f, maxStarRadiusEm = .20f, bounceEm = .105f;
constexpr float guideTrailEm = 1.35f;
constexpr float pulseRate = 8.f, swayDegrees = 12.f, swayRate = 4.f;
constexpr float haloScale = 2.7f, haloPulse = .48f;

RgbaColor starColor(SkColor color) {
    return {std::uint8_t(SkColorGetR(color)), std::uint8_t(SkColorGetG(color)),
            std::uint8_t(SkColorGetB(color)), std::uint8_t(SkColorGetA(color))};
}

SkPath starRays(float radius, float pulse) {
    // Alternate long and short rays, separated by the same inner radius.
    constexpr float valley = .22f, diagonal = .53f, rayPulse = .16f;
    SkPathBuilder star;
    for (int i = 0; i < 16; ++i) {
        const float angle = i * .39269908f;
        const float r = radius * (i % 2 ? valley : i % 4 ? diagonal : 1.f + rayPulse * pulse);
        const SkPoint point{r * std::cos(angle), r * std::sin(angle)};
        if (i == 0) star.moveTo(point);
        else star.lineTo(point);
    }
    return star.close().detach();
}
}

float ScanlineShape::starRadius() const {
    const float em = std::max(1.f, fontPx);
    return std::clamp(.10f * em + .24f * bandWidth, minStarRadiusEm * em, maxStarRadiusEm * em);
}

SkPoint ScanlineShape::starCenter(float front, float crossEdge, float progress, bool vertical) const {
    const float arc = std::sin(std::clamp(progress, 0.f, 1.f) * 3.141593f);
    const float offset = starRadius() + std::max(1.f, fontPx) * (starGapEm + bounceEm * arc);
    return vertical ? SkPoint{crossEdge - offset, front} : SkPoint{front, crossEdge + offset};
}

void ScanlineShape::GuideColorAverage::add(SkColor4f color) {
    // Transparent stops contribute coverage but must not tint the visible light.
    red += color.fR * color.fA;
    green += color.fG * color.fA;
    blue += color.fB * color.fA;
    alpha += color.fA;
    ++count;
}

std::optional<SkColor> ScanlineShape::GuideColorAverage::color() const {
    if (!count) return std::nullopt;
    if (alpha <= 0.f) return SK_ColorTRANSPARENT;
    return SkColor4f{red / alpha, green / alpha, blue / alpha, alpha / count}.toSkColor();
}

// Sample the same wipe axis as the text. Accumulate the active paint across
// the whole role run instead of replaying the gradient with every character.
void ScanlineShape::GuideColorAverage::addGlyph(const SkRect& ink, bool vertical, SkPaint fill,
                                               std::optional<SkPaint> before) {
    if (!fill.getShader() && (!before || !before->getShader())) {
        add(fill.getColor4f());
        if (before) add(before->getColor4f());
        return;
    }
    const float span = vertical ? ink.height() : ink.width();
    const int steps = int(std::clamp(std::ceil(span), 1.f, 256.f));
    const float scale = steps / span;
    SkBitmap strip;
    strip.allocN32Pixels(vertical ? 1 : steps, vertical ? steps : 1);
    SkCanvas canvas(strip);
    canvas.translate(vertical ? .5f : 0.f, vertical ? 0.f : .5f);
    canvas.scale(vertical ? 1.f : scale, vertical ? scale : 1.f);
    canvas.translate(vertical ? -ink.centerX() : -ink.left(), vertical ? -ink.top() : -ink.centerY());
    // Brighten straddles both sides of the wipe. Give each side half the weight.
    if (before) fill.setAlphaf(fill.getAlphaf() * .5f);
    fill.setBlendMode(SkBlendMode::kSrc);
    canvas.drawPaint(fill);
    if (before) {
        before->setAlphaf(before->getAlphaf() * .5f);
        before->setBlendMode(SkBlendMode::kPlus);
        canvas.drawPaint(*before);
    }
    for (int i = 0; i < steps; ++i)
        add(SkColor4f::FromColor(strip.getColor(vertical ? 0 : i, vertical ? i : 0)));
}

ScanlineShape ScanlineShape::withColor(std::optional<SkColor> color) const {
    auto shape = *this;
    if (color) {
        shape.outer = starColor(*color);
        shape.inner = lighten(shape.outer, kind == Kind::Flame ? .40f : innerLightening);
        if (kind == Kind::Flame) shape.core = lighten(shape.outer, .80f);
    }
    return shape;
}

void ScanlineShape::drawGuide(SkCanvas& canvas, int timeMs, bool vertical, bool reverse,
                              const std::function<std::optional<StarSample>(int)>& sample,
                              std::optional<float> trailProgress) const {
    if (trailProgress && *trailProgress >= 1.f) return;
    constexpr int lifetimeMs = 250, smoothingMs = 150, stepMs = 5;
    constexpr int halfWindow = smoothingMs / stepMs;
    constexpr int colorBlendMs = 100; // Each side of a color change.
    constexpr int colorRadius = colorBlendMs / stepMs;
    static_assert(colorRadius <= halfWindow);
    constexpr int count = lifetimeMs / stepMs + 2 * halfWindow + 1;
    std::array<std::optional<StarSample>, count> path{};
    path[halfWindow] = sample(timeMs);
    if (!path[halfWindow] || path[halfWindow]->opacity <= 0.f) return;

    // Share one time grid between the head and trail. The wipe jumps between
    // glyphs set apart by wide readings; the smoother turns that into a glide.
    for (int direction : {-1, 1}) {
        for (int i = halfWindow + direction; i >= 0 && i < count; i += direction) {
            const auto point = sample(timeMs + (halfWindow - i) * stepMs);
            if (!point || point->opacity <= 0.f) break;
            path[i] = point;
        }
    }
    // Blend in linear light to keep the glow bright between unlike hues.
    // Convert each time sample once, shared by the head and its trail.
    std::array<SkV4, count> colors{};
    if (path[halfWindow]->color) {
        for (int i = 0; i < count; ++i) {
            if (!path[i] || !path[i]->color) continue;
            const auto [r, g, b, a] = linearColor(starColor(*path[i]->color));
            colors[i] = {r * a, g * a, b * a, a};
        }
    }
    const auto blendedColor = [&](int i) {
        float total = colorRadius + 1.f;
        auto sum = colors[i] * total;
        for (int j = 1; j <= colorRadius && path[i - j] && path[i + j]; ++j) {
            const float weight = colorRadius + 1.f - j;
            sum = sum + (colors[i - j] + colors[i + j]) * weight;
            total += 2.f * weight;
        }
        if (sum.w <= 0.f) return SkColor(SK_ColorTRANSPARENT);
        using krok::subtitle::native::linearToSrgb;
        return SkColor4f{linearToSrgb(sum.x / sum.w), linearToSrgb(sum.y / sum.w),
                         linearToSrgb(sum.z / sum.w), sum.w / total}.toSkColor();
    };
    // Smooth the path in both directions in time, without delaying constant-speed motion.
    // Shrink both sides equally near the start or end. Opacity stays on its own clock.
    const auto smoothed = [&](int i) {
        auto result = *path[i];
        if (result.color) result.color = blendedColor(i);
        SkPoint delta{0, 0};
        float weight = halfWindow + 1.f;
        for (int j = 1; j <= halfWindow && path[i - j] && path[i + j]; ++j) {
            const float w = halfWindow + 1.f - j;
            const auto backward = path[i - j]->center - result.center;
            const auto forward = path[i + j]->center - result.center;
            delta += (backward + forward) * w;
            weight += 2.f * w;
        }
        result.center += delta * (1.f / weight);
        return result;
    };
    const auto head = smoothed(halfWindow);
    const float reach = guideTrailEm * std::max(1.f, fontPx);
    const float radius = starRadius();
    const float spacing = std::max(.45f, radius * .085f);
    const float alpha = head.opacity * fadeAt(timeMs) / 255.f;
    SkPaint paint;
    paint.setAntiAlias(true);
    auto previous = head;
    float length = 0.f, next = spacing;
    for (int age = stepMs; age <= lifetimeMs && next < reach; age += stepMs) {
        const int i = halfWindow + age / stepMs;
        if (!path[i]) break;
        const auto past = smoothed(i);
        // Each trail point keeps the blended color from its own timestamp.
        const auto trail = withColor(past.color);
        const auto delta = past.center - previous.center;
        const float distance = delta.length();
        while (next < length + distance && next < reach) {
            const float u = (next - length) / distance;
            const auto center = previous.center + delta * u;
            const float ageMs = float(age - stepMs) + u * stepMs;
            const float elapsed = ageMs / lifetimeMs + trailProgress.value_or(0.f);
            if (trailProgress && elapsed >= 1.f) return;
            const float remaining = 1.f - std::max(next / reach, elapsed);
            const float weight = alpha * trail.outer.alpha * remaining * std::lerp(previous.opacity, past.opacity, u);
            const float width = radius * (.035f + .125f * remaining);
            paint.setColor4f(opaque(trail.outer, .17f * weight));
            canvas.drawCircle(center, 2.f * width, paint);
            paint.setColor4f(opaque(trail.inner, .57f * weight));
            canvas.drawCircle(center, width, paint);
            next += spacing;
        }
        length += distance;
        previous = past;
    }
    if (!trailProgress) withColor(head.color).drawStar(canvas, timeMs, head.center, head.opacity, vertical, reverse);
}

void ScanlineShape::drawStar(SkCanvas& canvas, int timeMs, SkPoint center, float opacity,
                             bool vertical, bool reverse) const {
    const float alpha = opacity * fadeAt(timeMs) * outer.alpha / 255.f;
    if (alpha <= 0.f) return;
    const float radius = starRadius();
    const float t = timeMs * .001f;
    SkAutoCanvasRestore local(&canvas, true);
    canvas.translate(center.x(), center.y());
    if (vertical) canvas.rotate(90.f);
    if (reverse) canvas.scale(-1.f, 1.f);
    SkPaint paint;
    paint.setAntiAlias(true);
    const float pulse = .5f + .5f * std::cos(pulseRate * t);
    const SkColor4f glow[] = {opaque(inner, .94f), opaque(outer, .47f), opaque(outer, 0)};
    const float falloff[] = {0, .27f, 1};
    const float halo = radius * (haloScale + haloPulse * pulse);
    paint.setShader(SkShaders::RadialGradient({0, 0}, halo,
        SkGradient({glow, falloff, SkTileMode::kClamp}, SkGradient::Interpolation{})));
    paint.setAlphaf(alpha);
    canvas.drawCircle(0, 0, halo, paint);
    paint.setShader(nullptr);
    canvas.rotate(swayDegrees * std::sin(swayRate * t));
    const auto shape = starRays(radius, pulse);
    paint.setColor4f(opaque(outer, alpha));
    paint.setStyle(SkPaint::kStrokeAndFill_Style);
    paint.setStrokeWidth(.13f * radius);
    paint.setStrokeJoin(SkPaint::kRound_Join);
    canvas.drawPath(shape, paint);
    paint.setStyle(SkPaint::kFill_Style);
    paint.setColor4f(opaque(core, alpha));
    canvas.drawPath(shape, paint);
}

void ScanlineShape::draw(SkCanvas& canvas, int timeMs, float front, const SkRect& bodyInk,
                         std::optional<float> rubyTop) const {
    if (!*this || bodyInk.isEmpty() || kind == Kind::Image) return;
    const float opacity = std::clamp(fadeAt(timeMs), 0.f, 1.f);
    const float lineHeight = std::max(bodyInk.height(), 1.f);
    // Without readings the GPU's line-local target is the baseline, which never rises above the shape.
    const float targetTop = rubyTop ? *rubyTop - lineHeight * .18f : 0.f;
    if (kind == Kind::Flame) drawFlame(canvas, *this, timeMs, front, bodyInk, targetTop, rubyTop.has_value(), opacity);
    else if (kind == Kind::Bubble) drawBubbles(canvas, *this, timeMs, front, bodyInk, targetTop, rubyTop.has_value(), opacity);
}
}
