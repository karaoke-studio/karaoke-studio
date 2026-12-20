// Preset "neon_ring": a glowing spectrum ring (or line) with tumbling glass
// shards flying off it, light shafts, a lens flare and a chromatic lens.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkRRect.h"
#include "include/effects/SkImageFilters.h"

#include <algorithm>
#include <array>

namespace subtitle::skia::viz {
namespace {

struct Palette {
    SkColor4f core, glow, fill, bgInner, bgOuter;
};

Palette palette(VisualizerScheme scheme) {
    switch (scheme) {
    case VisualizerScheme::Default: return {rgb(0xe4f8ff), rgb(0x3fb4ff), rgb(0x2a7dff), rgb(0x46559e), rgb(0x090b1f)};
    case VisualizerScheme::Gold: return {rgb(0xfff3cf), rgb(0xffa726), rgb(0xff7a00), rgb(0x7a4614), rgb(0x120802)};
    case VisualizerScheme::Emerald: return {rgb(0xdcfff1), rgb(0x22e0a4), rgb(0x00b884), rgb(0x145c4c), rgb(0x02120e)};
    case VisualizerScheme::Ruby: return {rgb(0xffe0e0), rgb(0xff3b4e), rgb(0xd8102a), rgb(0x701626), rgb(0x140205)};
    case VisualizerScheme::Violet: return {rgb(0xeee2ff), rgb(0x9c62ff), rgb(0x6a2cff), rgb(0x46287f), rgb(0x0b061d)};
    case VisualizerScheme::Rose: return {rgb(0xffe2f4), rgb(0xff52bc), rgb(0xe0208e), rgb(0x722058), rgb(0x150412)};
    }
    return palette(VisualizerScheme::Default);
}

NeonColors neon(const Palette& colors) { return {colors.core, colors.glow, colors.fill}; }

void drawBackground(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint center,
                    float width, float height, float alpha) {
    const float diagonal = std::hypot(width, height);
    SkPaint paint;
    paint.setShader(radial(center, diagonal * .62f,
                           {withAlpha(mix(colors.bgInner, colors.glow, .10f + .12f * frame.low), alpha),
                            withAlpha(mix(colors.bgInner, colors.bgOuter, .55f), alpha), withAlpha(colors.bgOuter, alpha)},
                           {0.f, .42f, 1.f}));
    canvas.drawPaint(paint);
}

// Large, faint triangles drifting slowly around the centre give the backdrop depth.
void drawBackgroundBlocks(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs,
                          SkPoint center, float width, float height, float unit, float alpha) {
    const float diagonal = std::hypot(width, height);
    const double seconds = double(tMs) / 1000.0;
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    constexpr int kBlocks = 7;
    for (int block = 0; block < kBlocks; ++block) {
        const auto h = [block](std::uint32_t salt) { return hash01(std::uint32_t(block), 0xb10cu ^ salt); };
        const float orbit = float(seconds) * (.006f + .012f * h(1)) * (h(2) < .5f ? 1.f : -1.f);
        const SkPoint middle = polar(center, diagonal * (.16f + .30f * h(3)), h(4) * 2.f * kPi + orbit);
        const float size = (260.f + 380.f * h(5)) * unit;
        const float spin = h(6) * 2.f * kPi + float(seconds) * (.02f + .03f * h(7)) * (h(8) < .5f ? 1.f : -1.f);
        SkPathBuilder triangle;
        for (int corner = 0; corner < 3; ++corner) {
            const float a = spin + float(corner) * 2.f * kPi / 3.f + (h(9 + corner) - .5f) * .6f;
            const SkPoint p = polar(middle, size * (.55f + .45f * h(12 + corner)), a);
            corner == 0 ? triangle.moveTo(p) : triangle.lineTo(p);
        }
        triangle.close();
        paint.setColor4f(withAlpha(colors.glow, alpha * (.008f + .016f * h(15)) * (.6f + .9f * frame.low)));
        canvas.drawPath(triangle.detach(), paint);
    }
}

// Soft light shafts behind the ring; each shaft breathes with one band.
void drawLightShafts(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint center,
                     float width, float height, int tMs, float alpha) {
    const float diagonal = std::hypot(width, height);
    const float turn = float(tMs) * .000035f; // a slow drift, about 7° per minute
    const int bands = std::max(int(frame.bands.size()), 1);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    constexpr int kShafts = 26;
    // All shafts share one blurred additive layer: soft edges at the cost of a single blur.
    const float sigma = 6.f * std::min(width, height) / 1080.f;
    SkPaint layer;
    layer.setBlendMode(SkBlendMode::kPlus);
    layer.setImageFilter(SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr));
    SkAutoCanvasRestore restoreLayer(&canvas, false);
    canvas.saveLayer(nullptr, &layer);
    for (int index = 0; index < kShafts; ++index) {
        const float jitter = hash01(std::uint32_t(index), 0x5a17u);
        const float angle = (float(index) + jitter * .8f) / float(kShafts) * 2.f * kPi
            + turn * (jitter < .5f ? 1.f : -1.f);
        const float energy = frame.bands[std::size_t((index * 7) % bands)];
        const float length = diagonal * (.22f + .30f * hash01(std::uint32_t(index), 0x91c3u)) * (.7f + .5f * energy);
        const float spread = (.008f + .016f * hash01(std::uint32_t(index), 0x3d2bu)) * kPi;
        const float strength = alpha * (.035f + .15f * energy * energy) * (.5f + .5f * frame.level);
        if (strength <= .003f) continue;
        paint.setShader(radial(center, length, {withAlpha(colors.glow, strength), withAlpha(colors.glow, strength * .25f),
                                                withAlpha(colors.glow, 0.f)},
                               {0.f, .35f, 1.f}));
        SkPathBuilder shaft;
        shaft.moveTo(center);
        shaft.lineTo(center.x() + std::cos(angle - spread) * length, center.y() + std::sin(angle - spread) * length);
        shaft.lineTo(center.x() + std::cos(angle + spread) * length, center.y() + std::sin(angle + spread) * length);
        shaft.close();
        canvas.drawPath(shaft.detach(), paint);
    }
}

struct Vec3 {
    float x, y, z;
};

Vec3 rotate(Vec3 v, Vec3 axis, float angle) {
    // Rodrigues' rotation formula.
    const float c = std::cos(angle), s = std::sin(angle);
    const float dot = axis.x * v.x + axis.y * v.y + axis.z * v.z;
    const Vec3 cross{axis.y * v.z - axis.z * v.y, axis.z * v.x - axis.x * v.z, axis.x * v.y - axis.y * v.x};
    return {v.x * c + cross.x * s + axis.x * dot * (1.f - c), v.y * c + cross.y * s + axis.y * dot * (1.f - c),
            v.z * c + cross.z * s + axis.z * dot * (1.f - c)};
}

float smooth01(float edge0, float edge1, float x) {
    const float t = std::clamp((x - edge0) / (edge1 - edge0), 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

// Thin glass triangles thrown off the shape, tumbling in 3D as they fly out.
// `origin` places a shard's start and returns its outward direction.
template <typename Origin>
void drawShards(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float unit,
                float reach, float alpha, float flash, float intensity, Origin&& origin) {
    const double clock = motionClock(tMs, frame, 1.6f);
    SkPaint fill;
    fill.setAntiAlias(true);
    fill.setBlendMode(SkBlendMode::kPlus);
    SkPaint edge = fill;
    edge.setStyle(SkPaint::kStroke_Style);
    edge.setStrokeJoin(SkPaint::kRound_Join);
    edge.setStrokeWidth(std::max(1.1f * unit, .6f));
    const int count = int(std::round(84.f * std::clamp(intensity, .5f, 1.6f)));
    forEachParticle(count, clock, 3.4f, .45f, 0x5ad0u, [&](const Particle& particle) {
        const auto h = [&](std::uint32_t salt) { return hash01(particle.seed, salt); };
        const float fade = smooth01(0.f, .08f, particle.age) * (1.f - smooth01(.5f, 1.f, particle.age));
        const float a = alpha * fade * (.7f + .3f * flash);
        if (a <= .004f) return;
        SkPoint start, direction;
        origin(h, start, direction);
        // Most shards linger near the shape; a few fly far out.
        const float travel = (1.f - std::pow(1.f - particle.age, 2.2f)) * reach * (.12f + .6f * h(3) * h(3));
        const SkPoint middle{start.x() + direction.x() * travel, start.y() + direction.y() * travel};
        const float size = unit * (14.f + 40.f * h(5) * h(5)) * (.7f + .6f * particle.age);
        Vec3 axis{h(6) - .5f, h(7) - .5f, h(8) - .5f};
        const float norm = std::max(std::sqrt(axis.x * axis.x + axis.y * axis.y + axis.z * axis.z), 1e-3f);
        axis = {axis.x / norm, axis.y / norm, axis.z / norm};
        const float spin = float(clock) * (h(9) * 2.f - 1.f) * 4.f + h(10) * 2.f * kPi;
        SkPathBuilder triangle;
        for (int corner = 0; corner < 3; ++corner) {
            const float angle = float(corner) * 2.f * kPi / 3.f + (h(11 + corner) - .5f) * 1.2f;
            const float length = size * (.45f + .55f * h(14 + corner));
            const Vec3 turned = rotate({std::cos(angle) * length, std::sin(angle) * length, 0.f}, axis, spin);
            const float depth = 1.f / (1.f + turned.z / (size * 8.f)); // a touch of perspective
            const SkPoint p{middle.x() + turned.x * depth, middle.y() + turned.y * depth};
            corner == 0 ? triangle.moveTo(p) : triangle.lineTo(p);
        }
        triangle.close();
        const SkPath shard = triangle.detach();
        fill.setColor4f(withAlpha(colors.glow, a * .26f));
        canvas.drawPath(shard, fill);
        edge.setColor4f(withAlpha(mix(colors.core, colors.glow, .25f), a * .9f));
        canvas.drawPath(shard, edge);
    });
}

// Bands mirror left/right from the top of the ring: lows at the top, highs meet at the bottom.
float mirroredAngle(int spike, int bands) {
    const int band = spike < bands ? spike : 2 * bands - 1 - spike;
    const float offset = (float(band) + .5f) / float(bands) * kPi;
    return -kPi * .5f + (spike < bands ? offset : -offset);
}

void drawCircularSpikes(SkCanvas& canvas, const std::vector<float>& heights, SkPoint center, float radius,
                        const Palette& colors, float unit, float alpha, float flash) {
    const int bands = int(heights.size());
    const int spikes = 2 * bands;
    // Spikes ordered clockwise around the circle.
    std::vector<std::pair<float, float>> order(static_cast<std::size_t>(spikes));
    for (int spike = 0; spike < spikes; ++spike) {
        const int band = spike < bands ? spike : 2 * bands - 1 - spike;
        float angle = mirroredAngle(spike, bands);
        if (angle < -kPi * .5f) angle += 2.f * kPi;
        order[std::size_t(spike)] = {angle, heights[std::size_t(band)]};
    }
    std::sort(order.begin(), order.end());
    const float half = kPi / float(spikes) * .92f;
    SkPathBuilder outer, inner;
    for (int index = 0; index < spikes; ++index) {
        const auto [angle, height] = order[std::size_t(index)];
        const SkPoint left = polar(center, radius, angle - half);
        const SkPoint tip = polar(center, radius + std::max(height, 1.5f * unit), angle);
        const SkPoint inwards = polar(center, radius - std::max(height * .42f, 1.f * unit), angle);
        const SkPoint right = polar(center, radius, angle + half);
        if (index == 0) {
            outer.moveTo(left);
            inner.moveTo(left);
        } else {
            outer.lineTo(left);
            inner.lineTo(left);
        }
        outer.lineTo(tip);
        outer.lineTo(right);
        inner.lineTo(inwards);
        inner.lineTo(right);
    }
    outer.close();
    inner.close();
    SkPathBuilder both;
    both.addPath(outer.detach());
    both.addPath(inner.detach());
    both.setFillType(SkPathFillType::kEvenOdd);
    const SkPath outline = both.detach();
    drawNeon(canvas, outline, &outline, neon(colors), unit, alpha, flash);
}

void drawCircularBands(SkCanvas& canvas, const std::vector<float>& heights, SkPoint center, float radius,
                       const Palette& colors, float unit, float alpha, float flash) {
    const int bands = int(heights.size());
    const float barWidth = std::max(2.f * kPi * radius / float(2 * bands) * .55f, 1.5f * unit);
    SkPathBuilder bars;
    for (int spike = 0; spike < 2 * bands; ++spike) {
        const float height = std::max(heights[std::size_t(spike < bands ? spike : 2 * bands - 1 - spike)], 3.f * unit);
        const float angle = mirroredAngle(spike, bands);
        const SkRect bar = SkRect::MakeLTRB(radius + 4.f * unit, -barWidth * .5f, radius + 4.f * unit + height,
                                            barWidth * .5f);
        SkMatrix place = SkMatrix::RotateRad(angle);
        place.postTranslate(center.x(), center.y());
        bars.addPath(SkPath::RRect(SkRRect::MakeRectXY(bar, barWidth * .5f, barWidth * .5f)), place);
    }
    bars.addCircle(center.x(), center.y(), radius);
    drawNeon(canvas, bars.detach(), nullptr, neon(colors), unit, alpha, flash);
}

// Lows sit in the middle of the line and mirror outwards to the highs at both ends.
float linearX(int spike, int bands, float left, float right) {
    const float middle = (left + right) * .5f, half = (right - left) * .5f;
    const int band = spike < bands ? bands - 1 - spike : spike - bands;
    const float offset = (float(band) + .5f) / float(bands) * half;
    return spike < bands ? middle - offset : middle + offset;
}

void drawLinearSpikes(SkCanvas& canvas, const std::vector<float>& heights, float width, float baseline,
                      const Palette& colors, float unit, float alpha, float flash) {
    const int bands = int(heights.size());
    const float left = width * .08f, right = width * .92f;
    const float half = (right - left) / float(4 * bands) * .92f;
    SkPathBuilder upper, lower;
    upper.moveTo(0, baseline);
    lower.moveTo(0, baseline);
    for (int spike = 0; spike < 2 * bands; ++spike) {
        const int band = spike < bands ? bands - 1 - spike : spike - bands;
        const float x = linearX(spike, bands, left, right), height = std::max(heights[std::size_t(band)], 1.5f * unit);
        upper.lineTo(x - half, baseline);
        upper.lineTo(x, baseline - height);
        upper.lineTo(x + half, baseline);
        lower.lineTo(x - half, baseline);
        lower.lineTo(x, baseline + height * .85f);
        lower.lineTo(x + half, baseline);
    }
    upper.lineTo(width, baseline);
    lower.lineTo(width, baseline);
    SkPathBuilder both;
    both.addPath(upper.detach());
    both.addPath(lower.detach());
    const SkPath outline = both.detach();
    drawNeon(canvas, outline, &outline, neon(colors), unit, alpha, flash);
}

void drawLinearBands(SkCanvas& canvas, const std::vector<float>& heights, float width, float baseline,
                     const Palette& colors, float unit, float alpha, float flash) {
    const int bands = int(heights.size());
    const float left = width * .08f, right = width * .92f;
    const float barWidth = std::max((right - left) / float(2 * bands) * .5f, 1.5f * unit);
    SkPathBuilder bars;
    for (int spike = 0; spike < 2 * bands; ++spike) {
        const int band = spike < bands ? bands - 1 - spike : spike - bands;
        const float x = linearX(spike, bands, left, right), height = std::max(heights[std::size_t(band)], 2.f * unit);
        const auto bar = SkRect::MakeLTRB(x - barWidth * .5f, baseline - height, x + barWidth * .5f,
                                          baseline + height * .85f);
        bars.addRRect(SkRRect::MakeRectXY(bar, barWidth * .5f, barWidth * .5f));
    }
    bars.moveTo(0, baseline);
    bars.lineTo(width, baseline);
    drawNeon(canvas, bars.detach(), nullptr, neon(colors), unit, alpha, flash);
}
} // namespace

void drawNeonRing(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha) {
    const auto colors = palette(visualizer.scheme);
    const float unit = std::min(width, height) / 1080.f;
    const SkPoint center{width * .5f, height * .5f};
    if (visualizer.background) {
        drawBackground(canvas, colors, frame, center, width, height, alpha);
        drawBackgroundBlocks(canvas, colors, frame, tMs, center, width, height, unit, alpha);
    }
    drawLightShafts(canvas, colors, frame, center, width, height, tMs, alpha * (visualizer.background ? 1.f : .6f));
    const float flash = std::clamp(frame.pulse, 0.f, 1.f);
    const bool circular = visualizer.variant == VisualizerVariant::Default
        || visualizer.variant == VisualizerVariant::CircularBands;
    const float radius = 235.f * unit * (1.f + .05f * flash);
    const bool spikes = visualizer.variant == VisualizerVariant::Default
        || visualizer.variant == VisualizerVariant::LinearSpikes;
    const auto heights = displayHeights(frame.bands, spikes ? 24 : 40, (circular ? 200.f : 260.f) * unit,
                                        visualizer.intensity);

    const SkMatrix camera = cameraMatrix(tMs, frame, center, unit, .025f, 14.f, .8f);
    const float diagonal = std::hypot(width, height);
    {
        SkAutoCanvasRestore shardCamera(&canvas, true);
        canvas.concat(camera);
        if (circular) {
            drawShards(canvas, colors, frame, tMs, unit, diagonal * .5f, alpha, flash, visualizer.intensity,
                       [&](const auto& h, SkPoint& start, SkPoint& direction) {
                           const float angle = h(1) * 2.f * kPi;
                           start = polar(center, radius * (.95f + .1f * h(2)), angle);
                           direction = {std::cos(angle), std::sin(angle)};
                       });
        } else {
            const float left = width * .08f, right = width * .92f;
            drawShards(canvas, colors, frame, tMs, unit, height * .55f, alpha, flash, visualizer.intensity,
                       [&](const auto& h, SkPoint& start, SkPoint& direction) {
                           start = {left + (right - left) * h(1), center.y()};
                           const float tilt = (h(2) - .5f) * .9f;
                           const float up = h(4) < .5f ? -1.f : 1.f;
                           direction = {std::sin(tilt), up * std::cos(tilt)};
                       });
        }
    }

    SkAutoCanvasRestore restore(&canvas, true);
    // The shape and its flare go through a chromatic lens that splits harder on the kick.
    LensLayer lens(canvas, tMs, center, unit, alpha * (.16f + .34f * flash), 0.f);
    canvas.concat(camera);
    drawStarFlare(canvas, center, colors.glow, unit,
                  alpha * (circular ? .25f + .55f * frame.low + .25f * flash : .15f + .45f * frame.low + .2f * flash),
                  tMs, circular ? 1.f : .8f);
    if (circular && visualizer.cover) drawCover(canvas, *visualizer.cover, center, radius * .8f, alpha);
    if (circular) {
        SkPaint core;
        core.setBlendMode(SkBlendMode::kPlus);
        core.setShader(radial(center, radius * 1.15f,
                              {withAlpha(colors.glow, alpha * (.05f + .14f * frame.low)), withAlpha(colors.glow, 0.f)},
                              {0.f, 1.f}));
        canvas.drawCircle(center, radius * 1.15f, core);
    }
    switch (visualizer.variant) {
    case VisualizerVariant::Default:
        drawCircularSpikes(canvas, heights, center, radius, colors, unit, alpha, flash);
        break;
    case VisualizerVariant::CircularBands:
        drawCircularBands(canvas, heights, center, radius, colors, unit, alpha, flash);
        break;
    case VisualizerVariant::LinearSpikes:
        drawLinearSpikes(canvas, heights, width, center.y(), colors, unit, alpha, flash);
        break;
    case VisualizerVariant::LinearBands:
        drawLinearBands(canvas, heights, width, center.y(), colors, unit, alpha, flash);
        break;
    default:
        break;
    }
    lens.finish();
    if (visualizer.progress) {
        drawProgressBar(canvas, progressAt(visualizer, tMs), width * .08f, width * .92f, height - 64.f * unit,
                        colors.core, colors.glow, unit, alpha);
    }
}

} // namespace subtitle::skia::viz
