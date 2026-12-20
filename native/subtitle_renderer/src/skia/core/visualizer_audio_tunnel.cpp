// Preset "audio_tunnel" (modelled on template 3, "Audio React Tunnel"): rings of
// thick, white-hot neon arcs rushing towards the camera in perspective, each arc
// tipped with a bright dot and lengthened by its spectrum band; rings close to the
// lens fall out of focus. The "hexagon" shape builds the tunnel from hexagon frames
// with chevrons of circuit lines on both sides. A black logo disc (or the cover)
// sits at the vanishing point.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"

#include <algorithm>
#include <array>
#include <cmath>

namespace subtitle::skia::viz {
namespace {

constexpr int kRings = 22;
constexpr float kNear = .16f; // depth where a ring passes the camera
constexpr float kFar = 3.2f;  // depth where a ring appears

struct Palette {
    SkColor4f bgCenter, bgEdge, line, glow, spark;
};

Palette palette(VisualizerScheme scheme) {
    switch (scheme) {
    case VisualizerScheme::Default: return {rgb(0x26092e), rgb(0x040208), rgb(0xff2a62), rgb(0x6c48ff), rgb(0xb8d4ff)};
    case VisualizerScheme::Gold: return {rgb(0x3a2006), rgb(0x070301), rgb(0xffa526), rgb(0xff6a12), rgb(0xffe6b0)};
    case VisualizerScheme::Emerald: return {rgb(0x06301f), rgb(0x010504), rgb(0x2cf08e), rgb(0x10a87a), rgb(0xc8ffe8)};
    case VisualizerScheme::Ruby: return {rgb(0x3a0612), rgb(0x070103), rgb(0xff3a52), rgb(0xc81a5a), rgb(0xffc8d0)};
    case VisualizerScheme::Violet: return {rgb(0x1a0c4a), rgb(0x03020a), rgb(0x8c5cff), rgb(0x4a3cff), rgb(0xa8e0ff)};
    case VisualizerScheme::Rose: return {rgb(0x3e0e34), rgb(0x080207), rgb(0xff6ac8), rgb(0xb04cff), rgb(0xffe0f4)};
    }
    return palette(VisualizerScheme::Default);
}

void drawBackground(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
                    float width, float height, float unit, float alpha) {
    SkPaint paint;
    const float diagonal = std::hypot(width, height);
    paint.setShader(radial(center, diagonal * .6f,
                           {withAlpha(mix(colors.bgCenter, colors.line, .08f + .12f * frame.low), alpha),
                            withAlpha(mix(colors.bgCenter, colors.bgEdge, .6f), alpha), withAlpha(colors.bgEdge, alpha)},
                           {0.f, .45f, 1.f}));
    canvas.drawPaint(paint);
    paint.setBlendMode(SkBlendMode::kPlus);
    // A light just above the frame.
    const SkPoint top{center.x(), -height * .04f};
    paint.setShader(radial(top, height * .32f,
                           {withAlpha(SkColor4f{1, 1, 1, 1}, alpha * (.35f + .25f * frame.low)),
                            withAlpha(colors.glow, alpha * .12f), withAlpha(colors.glow, 0.f)},
                           {0.f, .3f, 1.f}));
    canvas.drawPaint(paint);
    paint.setShader(nullptr);
    // Hexagonal bokeh around the edges.
    const double seconds = double(tMs) / 1000.0;
    for (int index = 0; index < 16; ++index) {
        const auto h = [index](std::uint32_t salt) { return hash01(std::uint32_t(index), 0x7b0cu ^ salt); };
        const float angle = h(1) * 2.f * kPi + float(seconds) * .02f * (h(2) - .5f);
        const float reach = diagonal * (.28f + .25f * h(3)) * (1.f + .03f * smoothNoise(seconds * .2, 300u + index));
        const SkPoint at = polar(center, reach, angle);
        drawBokeh(canvas, at, (14.f + 30.f * h(4)) * unit, mix(colors.spark, colors.glow, h(5) * .6f),
                  alpha * (.10f + .14f * h(6)) * (.6f + .8f * frame.level), true);
    }
}

// Screen radius of something `depth` away, for a tunnel of the given focal size.
float project(float focal, float depth) { return focal / std::max(depth, .01f); }

// 0 near the vanishing point, 1 once the ring is well in view, back to 0 behind the camera.
float ringFade(float radius, float logo, float diagonal) {
    const float in = std::clamp((radius - logo * .9f) / (logo * .8f), 0.f, 1.f);
    const float out = std::clamp((diagonal * .85f - radius) / (diagonal * .3f), 0.f, 1.f);
    return in * out;
}

struct RingFrame {
    float radius = 0, depth = 0, fade = 0, blur = 0, width = 0;
    std::uint32_t seed = 0;
};

std::vector<RingFrame> ringFrames(const VisualizerFrame& frame, int tMs, float focal, float logo, float diagonal,
                                  float unit) {
    const double travel = motionClock(tMs, frame, 1.4f) * .16;
    std::vector<RingFrame> rings;
    for (int ring = 0; ring < kRings; ++ring) {
        const double phase = travel + double(ring) / double(kRings);
        const double cycle = std::floor(phase);
        const float t = float(phase - cycle); // 0 = far, 1 = at the camera
        RingFrame r;
        r.depth = kFar + (kNear - kFar) * t;
        r.radius = project(focal, r.depth);
        r.fade = ringFade(r.radius, logo, diagonal);
        r.seed = std::uint32_t(ring) * 0x9e3779b1u ^ std::uint32_t(std::int64_t(cycle) * 0x85ebca6bLL);
        // Rings near the lens fall out of focus; the far ones stay sharp.
        const float focus = 330.f * unit;
        r.blur = std::clamp((r.radius - focus) / (18.f * unit), 0.f, 1.f) * std::min(r.radius / focus, 3.f) * 7.f * unit;
        r.width = std::clamp(r.radius * .016f, 2.f * unit, 16.f * unit);
        if (r.fade > .003f) rings.push_back(r);
    }
    // Far to near, so near rings land on top.
    std::sort(rings.begin(), rings.end(), [](const RingFrame& a, const RingFrame& b) { return a.radius < b.radius; });
    return rings;
}

void drawCircleRing(SkCanvas& canvas, const Palette& colors, const RingFrame& ring, const std::vector<float>& bands,
                    SkPoint center, int tMs, float unit, float alpha) {
    const auto h = [&](std::uint32_t salt) { return hash01(ring.seed, salt); };
    const int grooves = 3 + int(h(1) * 5.f);
    const float spin = float(tMs) * .001f * (.08f + .18f * h(2)) * (h(3) < .5f ? -1.f : 1.f);
    const bool accent = h(4) < .28f; // some rings glow in the second colour
    const SkColor4f color = accent ? colors.glow : colors.line;
    const int count = int(bands.size());
    for (int groove = 0; groove < grooves; ++groove) {
        const auto g = [&](std::uint32_t salt) { return hash01(ring.seed ^ std::uint32_t(groove * 7919), salt); };
        const float radius = ring.radius * (1.f + (float(groove) - float(grooves - 1) * .5f) * .026f);
        const int band = int(g(5) * float(count)) % std::max(count, 1);
        const float level = count ? bands[std::size_t(band)] : 0.f;
        const float sweep = std::clamp(.1f + .45f * g(6) + .55f * level, .06f, .94f) * 2.f * kPi;
        const float start = g(7) * 2.f * kPi + spin;
        SkPathBuilder arc;
        const SkRect oval = SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius,
                                             center.y() + radius);
        arc.arcTo(oval, start * 180.f / kPi, sweep * 180.f / kPi, true);
        const float soft = 1.f - .55f * std::clamp(ring.blur / (7.f * unit), 0.f, 1.f);
        const float a = alpha * ring.fade * soft * (.55f + .45f * g(8)) * (.75f + .5f * level);
        const float w = ring.width * (.75f + .5f * g(9));
        strokeHot(canvas, arc.detach(), color, w, a, .75f, ring.blur);
        if (ring.blur < 4.f * unit) {
            drawHotDot(canvas, polar(center, radius, start + sweep), w * .75f, colors.spark, a);
            if (g(10) < .5f) drawHotDot(canvas, polar(center, radius, start), w * .6f, colors.spark, a * .7f);
            for (int dot = 0; dot < 2; ++dot)
                drawHotDot(canvas, polar(center, radius * (1.f + .03f * (g(11 + dot) - .5f)), start + sweep * g(13 + dot)),
                           w * .45f, colors.spark, a * .6f);
        }
    }
}

void drawHexagonRing(SkCanvas& canvas, const Palette& colors, const RingFrame& ring, const std::vector<float>& bands,
                     SkPoint center, float unit, float alpha) {
    const auto h = [&](std::uint32_t salt) { return hash01(ring.seed, salt); };
    const float r = ring.radius;
    const auto vertex = [&](int i, float scale) { return polar(center, r * scale, float(i) * kPi / 3.f); };
    // The frame itself: a thin hexagon, pointed left and right.
    SkPathBuilder frame;
    for (int i = 0; i <= 6; ++i) i == 0 ? frame.moveTo(vertex(0, 1.f)) : frame.lineTo(vertex(i % 6, 1.f));
    const float a = alpha * ring.fade;
    strokeHot(canvas, frame.detach(), colors.glow, ring.width * .45f, a * .55f, .4f, ring.blur);
    // Chevrons of circuit lines on both sides, as many and as long as the band is loud.
    const int count = int(bands.size());
    const int band = int(h(5) * float(count)) % std::max(count, 1);
    const float level = count ? bands[std::size_t(band)] : 0.f;
    const int lines = 4 + int(6.f * std::clamp(level, 0.f, 1.f));
    for (int side = 0; side < 2; ++side) {
        const int tip = side == 0 ? 0 : 3; // right and left vertices
        for (int line = 0; line < lines; ++line) {
            const float inset = 1.f - .034f * float(line + 1);
            const float reach = std::clamp(.25f + .6f * level + .15f * hash01(ring.seed, 20u + line), .15f, .95f);
            const SkPoint pointy = vertex(tip, inset);
            const SkPoint up = vertex((tip + 5) % 6, inset), down = vertex((tip + 1) % 6, inset);
            const SkPoint a0{pointy.x() + (up.x() - pointy.x()) * reach, pointy.y() + (up.y() - pointy.y()) * reach};
            const SkPoint a1{pointy.x() + (down.x() - pointy.x()) * reach, pointy.y() + (down.y() - pointy.y()) * reach};
            SkPathBuilder chevron;
            chevron.moveTo(a0);
            chevron.lineTo(pointy);
            chevron.lineTo(a1);
            const float soft = 1.f - .6f * std::clamp(ring.blur / (7.f * unit), 0.f, 1.f);
            const float la = a * soft * (.6f + .4f * level);
            const float w = ring.width * .32f;
            strokeHot(canvas, chevron.detach(), colors.line, w, la * 1.2f, .85f, ring.blur);
            if (ring.blur < 4.f * unit) {
                drawHotDot(canvas, a0, w * .7f, colors.spark, la);
                drawHotDot(canvas, a1, w * .7f, colors.spark, la);
            }
        }
    }
    // Dotted rails along the top and bottom edges.
    if (ring.blur < 6.f * unit) {
        for (int edge : {1, 4}) {
            const SkPoint p0 = vertex(edge, 1.f), p1 = vertex(edge + 1, 1.f);
            for (int dot = 1; dot < 8; ++dot) {
                const float t = float(dot) / 8.f;
                drawHotDot(canvas, {p0.x() + (p1.x() - p0.x()) * t, p0.y() + (p1.y() - p0.y()) * t},
                           ring.width * .22f, colors.spark, a * .5f);
            }
        }
    }
}

void drawSparks(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
                float focal, float logo, float diagonal, float unit, float alpha) {
    const double clock = motionClock(tMs, frame, 1.4f);
    forEachParticle(90, clock, 2.6f, .5f, 0x5a7cu, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float depth = kFar + (kNear * 1.4f - kFar) * p.age;
        const float radius = project(focal, depth) * (.85f + .3f * h(1));
        const float fade = ringFade(radius, logo, diagonal);
        const SkPoint at = polar(center, radius, h(2) * 2.f * kPi);
        drawHotDot(canvas, at, std::clamp(radius * .006f, 1.2f * unit, 5.f * unit), colors.spark,
                   alpha * fade * (.4f + .6f * h(3)) * (.5f + frame.high));
    });
}

void drawLogo(SkCanvas& canvas, const AudioVisualizer& visualizer, const Palette& colors, const VisualizerFrame& frame,
              SkPoint center, float radius, bool hexagon, float unit, float alpha) {
    SkPathBuilder shape;
    if (hexagon) {
        for (int i = 0; i <= 6; ++i) {
            const SkPoint p = polar(center, radius * 1.1f, float(i % 6) * kPi / 3.f);
            i == 0 ? shape.moveTo(p) : shape.lineTo(p);
        }
    } else {
        shape.addCircle(center.x(), center.y(), radius);
    }
    const SkPath outline = shape.detach();
    SkPaint disc;
    disc.setAntiAlias(true);
    disc.setColor4f(withAlpha(rgb(0x050308), alpha));
    canvas.drawPath(outline, disc);
    if (visualizer.cover) {
        SkAutoCanvasRestore clip(&canvas, true);
        canvas.clipPath(outline, true);
        drawCover(canvas, *visualizer.cover, center, radius * (hexagon ? 1.1f : 1.f), alpha);
    }
    strokeHot(canvas, outline, colors.line, 3.f * unit, alpha * (.7f + .3f * frame.pulse), .7f);
}
} // namespace

void drawAudioTunnel(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                     float width, float height, float alpha) {
    const auto colors = palette(visualizer.scheme);
    const float unit = std::min(width, height) / 1080.f;
    const SkPoint center{width * .5f, height * .5f};
    const float diagonal = std::hypot(width, height);
    const bool hexagon = visualizer.variant == VisualizerVariant::Hexagon;
    if (visualizer.background) drawBackground(canvas, colors, frame, tMs, center, width, height, unit, alpha);
    const float logo = 150.f * unit * (1.f + .04f * frame.pulse);
    const float focal = 150.f * unit * (1.f + .05f * frame.pulse);
    std::vector<float> bands = displayHeights(frame.bands, 24, 1.f, visualizer.intensity);
    const SkMatrix camera = cameraMatrix(tMs, frame, center, unit, .02f, 8.f, .5f);
    {
        SkAutoCanvasRestore restore(&canvas, true);
        canvas.concat(camera);
        BloomLayer bloom(canvas, unit, 1.1f + .4f * frame.pulse, 1.3f, withAlpha(colors.line, .6f));
        for (const RingFrame& ring : ringFrames(frame, tMs, focal, logo, diagonal, unit)) {
            if (hexagon) drawHexagonRing(canvas, colors, ring, bands, center, unit, alpha);
            else drawCircleRing(canvas, colors, ring, bands, center, tMs, unit, alpha);
        }
        drawSparks(canvas, colors, frame, tMs, center, focal, logo, diagonal, unit, alpha);
        bloom.finish();
        drawLogo(canvas, visualizer, colors, frame, center, logo, hexagon, unit, alpha);
    }
    if (visualizer.progress) {
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, logo + 14.f * unit, withAlpha(colors.spark, .18f),
                        colors.line, unit, alpha);
    }
}

} // namespace subtitle::skia::viz
