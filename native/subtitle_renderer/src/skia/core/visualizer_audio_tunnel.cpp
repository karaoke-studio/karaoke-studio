// Preset "audio_tunnel": a tunnel of glowing rings (or hexagon frames) flying
// towards the viewer, lit by the spectrum, with sparks running along the rings,
// a logo disc (or the cover) at the vanishing point and soft bokeh behind.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"

#include <algorithm>
#include <array>

namespace subtitle::skia::viz {
namespace {

constexpr int kRings = 16;
constexpr float kNear = .18f; // depth at which a ring reaches the camera
constexpr int kBuckets = 3;   // rings are drawn in three depth groups, one neon pass each

struct Palette {
    SkColor4f bgCenter, bgEdge, line, glow, spark;
};

Palette palette(VisualizerScheme scheme) {
    switch (scheme) {
    case VisualizerScheme::Default: return {rgb(0x2a0f4a), rgb(0x05030c), rgb(0xff6fd0), rgb(0x9b4dff), rgb(0x8fe8ff)};
    case VisualizerScheme::Gold: return {rgb(0x3a2108), rgb(0x080402), rgb(0xffd07a), rgb(0xff8a1e), rgb(0xfff2c8)};
    case VisualizerScheme::Emerald: return {rgb(0x06362c), rgb(0x010605), rgb(0x6dffc8), rgb(0x10b98a), rgb(0xd6fff2)};
    case VisualizerScheme::Ruby: return {rgb(0x3e0716), rgb(0x080104), rgb(0xff6a86), rgb(0xe0103c), rgb(0xffd2dc)};
    case VisualizerScheme::Violet: return {rgb(0x1c1052), rgb(0x03020b), rgb(0xb79bff), rgb(0x5a3cff), rgb(0x9ee6ff)};
    case VisualizerScheme::Rose: return {rgb(0x48123a), rgb(0x0a0308), rgb(0xffb0d8), rgb(0xff5aa8), rgb(0xfff0f8)};
    }
    return palette(VisualizerScheme::Default);
}

void drawBackground(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
                    float width, float height, float unit, float alpha) {
    SkPaint paint;
    const float diagonal = std::hypot(width, height);
    paint.setShader(radial(center, diagonal * .55f,
                           {withAlpha(mix(colors.bgCenter, colors.glow, .15f * frame.low), alpha),
                            withAlpha(colors.bgEdge, alpha)},
                           {0.f, 1.f}));
    canvas.drawPaint(paint);
    // Large soft bokeh discs drifting slowly.
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setAntiAlias(true);
    const double clock = double(tMs) / 1000.0;
    for (int index = 0; index < 14; ++index) {
        const auto h = [index](std::uint32_t salt) { return hash01(std::uint32_t(index), 0x7b0cu ^ salt); };
        const float x = width * (h(1) + .04f * std::sin(float(clock) * (.1f + .15f * h(2)) + h(3) * 6.28f));
        const float y = height * (h(4) + .04f * std::cos(float(clock) * (.1f + .15f * h(5)) + h(6) * 6.28f));
        const float r = (40.f + 120.f * h(7)) * unit;
        const float a = alpha * (.03f + .06f * h(8)) * (.7f + .6f * frame.level);
        const SkColor4f tint = h(9) < .5f ? colors.glow : colors.spark;
        paint.setShader(radial({x, y}, r, {withAlpha(tint, a), withAlpha(tint, a * .7f), withAlpha(tint, 0.f)},
                               {0.f, .7f, 1.f}));
        canvas.drawCircle(x, y, r, paint);
    }
}

// A ring at depth `z` (1 far .. kNear at the camera): either arc segments of a
// circle or the six edges of a hexagon, each segment present or missing by hash.
struct Ring {
    int id = 0;
    float radius = 0, z = 0, level = 0, fade = 0, spin = 0;
};

void addRing(SkPathBuilder& path, const Ring& ring, SkPoint center, bool hexagon) {
    if (hexagon) {
        // Six edges, a couple of them broken into chevron-like halves.
        for (int edge = 0; edge < 6; ++edge) {
            if (hash01(std::uint32_t(ring.id * 7 + edge), 0x6e1u) < .18f) continue;
            const float a0 = kPi / 6.f + float(edge) * kPi / 3.f, a1 = a0 + kPi / 3.f;
            const SkPoint p0 = polar(center, ring.radius, a0), p1 = polar(center, ring.radius, a1);
            if (hash01(std::uint32_t(ring.id * 7 + edge), 0x2c3u) < .35f) {
                const SkPoint mid{(p0.x() + p1.x()) * .5f, (p0.y() + p1.y()) * .5f};
                const SkPoint gapA{p0.x() + (mid.x() - p0.x()) * .8f, p0.y() + (mid.y() - p0.y()) * .8f};
                const SkPoint gapB{p1.x() + (mid.x() - p1.x()) * .8f, p1.y() + (mid.y() - p1.y()) * .8f};
                path.moveTo(p0);
                path.lineTo(gapA);
                path.moveTo(gapB);
                path.lineTo(p1);
            } else {
                path.moveTo(p0);
                path.lineTo(p1);
            }
        }
        return;
    }
    constexpr int kSegments = 9;
    const SkRect oval = SkRect::MakeLTRB(center.x() - ring.radius, center.y() - ring.radius, center.x() + ring.radius,
                                         center.y() + ring.radius);
    for (int segment = 0; segment < kSegments; ++segment) {
        const float h = hash01(std::uint32_t(ring.id * 13 + segment), 0x51au);
        if (h < .25f) continue;
        const float start = ring.spin + float(segment) * 360.f / float(kSegments);
        const float sweep = 360.f / float(kSegments) * (.35f + .6f * h);
        path.arcTo(oval, start, sweep, true);
    }
}

} // namespace

void drawAudioTunnel(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                     float width, float height, float alpha) {
    const float unit = std::min(width / 1920.f, height / 1080.f);
    const auto colors = palette(visualizer.scheme);
    const bool hexagon = visualizer.variant == VisualizerVariant::Hexagon;
    const SkPoint center{width * .5f, height * .5f};
    const float flash = std::clamp(frame.pulse, 0.f, 1.f);

    if (visualizer.background) drawBackground(canvas, colors, frame, tMs, center, width, height, unit, alpha);

    SkAutoCanvasRestore camera(&canvas, true);
    canvas.concat(cameraMatrix(tMs, frame, center, unit, .03f, .5f, .3f));

    // Rings at evenly spaced depths that scroll towards the camera; speed follows loudness.
    const double travel = motionClock(tMs, frame, 1.2f) * .22;
    const auto heights = displayHeights(frame.bands, kRings, 1.f, visualizer.intensity);
    const float baseRadius = 150.f * unit;
    std::array<SkPathBuilder, kBuckets> buckets;
    std::array<float, kBuckets> bucketFade{}, bucketLevel{};
    std::array<int, kBuckets> bucketCount{};
    std::vector<Ring> rings;
    for (int index = 0; index < kRings; ++index) {
        const double position = double(index) / double(kRings) + travel;
        const double cycle = std::floor(position);
        Ring ring;
        ring.id = index + int(cycle) * kRings; // a new ring shape each time it comes round
        const float phase = float(position - cycle);      // 0 far .. 1 near
        ring.z = 1.f - phase * (1.f - kNear);
        const int band = int(std::floor(phase * float(kRings - 1)));
        ring.level = heights[std::size_t(std::clamp(band, 0, kRings - 1))];
        ring.radius = baseRadius / ring.z * (1.f + .12f * ring.level);
        // Fade in from the distance, out as it passes the camera.
        ring.fade = std::clamp(phase * 5.f, 0.f, 1.f) * std::clamp((1.f - phase) * 6.f, 0.f, 1.f);
        ring.spin = hash01(std::uint32_t(ring.id), 0x3d1u) * 360.f
                    + float(tMs) * .006f * (ring.id % 2 ? 1.f : -1.f);
        if (ring.fade <= 0.f || ring.radius > std::hypot(width, height)) continue;
        const int bucket = std::min(int(phase * float(kBuckets)), kBuckets - 1);
        addRing(buckets[std::size_t(bucket)], ring, center, hexagon);
        bucketFade[std::size_t(bucket)] += ring.fade;
        bucketLevel[std::size_t(bucket)] += ring.level;
        ++bucketCount[std::size_t(bucket)];
        rings.push_back(ring);
    }
    for (int bucket = 0; bucket < kBuckets; ++bucket) {
        const int count = bucketCount[std::size_t(bucket)];
        if (count == 0) continue;
        const float fade = bucketFade[std::size_t(bucket)] / float(count);
        const float level = bucketLevel[std::size_t(bucket)] / float(count);
        const float depthScale = .55f + .45f * float(bucket) / float(kBuckets - 1);
        const SkPath path = buckets[std::size_t(bucket)].detach();
        const NeonColors neon{mix(colors.line, colors.spark, .25f * level), colors.glow, colors.glow};
        drawNeon(canvas, path, nullptr, neon, unit * depthScale * 1.6f,
                 alpha * fade * (.45f + .55f * std::min(level * 1.5f, 1.f)), flash, 1.f);
    }

    // Sparks running along the rings.
    SkPaint spark;
    spark.setAntiAlias(true);
    spark.setBlendMode(SkBlendMode::kPlus);
    for (const auto& ring : rings) {
        for (int k = 0; k < 3; ++k) {
            const float h = hash01(std::uint32_t(ring.id * 3 + k), 0x9a7u);
            const float angle = (ring.spin + float(tMs) * (.02f + .03f * h) * (k % 2 ? 1.f : -1.f)) * kPi / 180.f
                                + h * 6.28f;
            const SkPoint p = hexagon ? polar(center, ring.radius * .93f, angle) : polar(center, ring.radius, angle);
            const float r = (2.f + 3.f * ring.level) * unit / ring.z * .5f;
            const float a = alpha * ring.fade * (.5f + .5f * ring.level);
            spark.setShader(radial(p, r * 4.f, {withAlpha(SkColor4f{1, 1, 1, 1}, a), withAlpha(colors.spark, a * .5f),
                                                withAlpha(colors.spark, 0.f)},
                                   {0.f, .25f, 1.f}));
            canvas.drawCircle(p, r * 4.f, spark);
        }
    }

    // The vanishing point: a bloom on the beat and the logo disc.
    SkPaint bloom;
    bloom.setBlendMode(SkBlendMode::kPlus);
    bloom.setShader(radial(center, 420.f * unit, {withAlpha(colors.glow, alpha * (.18f + .4f * flash)),
                                                  withAlpha(colors.glow, 0.f)},
                           {0.f, 1.f}));
    canvas.drawCircle(center, 420.f * unit, bloom);
    const float disc = 112.f * unit * (1.f + .05f * frame.low);
    SkPaint paint;
    paint.setAntiAlias(true);
    if (visualizer.cover) {
        drawCover(canvas, *visualizer.cover, center, disc, alpha);
    } else {
        paint.setShader(radial(center, disc, {withAlpha(colors.bgEdge, alpha), withAlpha(colors.bgCenter, alpha)},
                               {.6f, 1.f}));
        canvas.drawCircle(center, disc, paint);
        paint.setShader(nullptr);
    }
    SkPathBuilder rim;
    rim.addCircle(center.x(), center.y(), disc);
    drawNeon(canvas, rim.detach(), nullptr, {colors.line, colors.glow, colors.glow}, unit * 1.4f, alpha, flash, .8f);
    if (visualizer.progress)
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, disc + 14.f * unit, colors.spark, colors.line,
                        unit, alpha);
}

} // namespace subtitle::skia::viz
