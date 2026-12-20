// Preset "hud_radar": a sci-fi HUD: tick rings and segmented arcs turning at
// their own speeds, a radial spectrum, a waveform ring, white streaks bursting
// out on beats and two small satellite dials; the "sweep" shape adds a radar
// beam lighting up blips as it passes.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

struct Palette {
    SkColor4f bgCenter, bgEdge, line, bright, accent;
};

Palette palette(VisualizerScheme scheme) {
    switch (scheme) {
    case VisualizerScheme::Default: return {rgb(0x0d3346), rgb(0x020a10), rgb(0x3fd0e8), rgb(0xd8fbff), rgb(0xff5a4e)};
    case VisualizerScheme::Gold: return {rgb(0x3a2a0c), rgb(0x080602), rgb(0xffbf4a), rgb(0xfff3d2), rgb(0x5ad8ff)};
    case VisualizerScheme::Emerald: return {rgb(0x08382a), rgb(0x010806), rgb(0x3df5a8), rgb(0xe4fff4), rgb(0xffd24a)};
    case VisualizerScheme::Ruby: return {rgb(0x3a0a16), rgb(0x080104), rgb(0xff5a72), rgb(0xffe4ea), rgb(0x5ae0ff)};
    case VisualizerScheme::Violet: return {rgb(0x20124a), rgb(0x04020c), rgb(0x9f86ff), rgb(0xf0ecff), rgb(0x3ef0d0)};
    case VisualizerScheme::Rose: return {rgb(0x44142e), rgb(0x0a0307), rgb(0xff8cc2), rgb(0xfff0f7), rgb(0x8ad8ff)};
    }
    return palette(VisualizerScheme::Default);
}

// Additive thin strokes with one wider, faint copy underneath standing in for glow.
struct Pen {
    SkPaint core, glow;
    Pen(SkColor4f color, float width, float alpha) {
        for (auto* paint : {&core, &glow}) {
            paint->setAntiAlias(true);
            paint->setStyle(SkPaint::kStroke_Style);
            paint->setBlendMode(SkBlendMode::kPlus);
        }
        core.setStrokeWidth(width);
        core.setColor4f(withAlpha(color, alpha));
        glow.setStrokeWidth(width * 4.f);
        glow.setColor4f(withAlpha(color, alpha * .16f));
    }
    void path(SkCanvas& canvas, const SkPath& p) const {
        canvas.drawPath(p, glow);
        canvas.drawPath(p, core);
    }
};

SkRect circleBounds(SkPoint center, float radius) {
    return SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius, center.y() + radius);
}

// Arc segments around a circle, turning at `degreesPerSecond`.
SkPath segmentedRing(SkPoint center, float radius, int segments, float fill, std::uint32_t salt, float rotation) {
    SkPathBuilder path;
    const SkRect oval = circleBounds(center, radius);
    for (int segment = 0; segment < segments; ++segment) {
        const float h = hash01(std::uint32_t(segment), salt);
        if (h > fill) continue;
        const float slot = 360.f / float(segments);
        path.arcTo(oval, rotation + float(segment) * slot, slot * (.25f + .7f * hash01(std::uint32_t(segment), salt ^ 9u)),
                   true);
    }
    return path.detach();
}

SkPath ticks(SkPoint center, float radius, int count, float shortLength, float longLength, int longEvery,
             float rotation) {
    SkPathBuilder path;
    for (int tick = 0; tick < count; ++tick) {
        const float angle = rotation + float(tick) * 2.f * kPi / float(count);
        const float length = tick % longEvery == 0 ? longLength : shortLength;
        path.moveTo(polar(center, radius, angle));
        path.lineTo(polar(center, radius + length, angle));
    }
    return path.detach();
}

void drawBackground(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint center,
                    float width, float height, float unit, float alpha) {
    SkPaint paint;
    const float diagonal = std::hypot(width, height);
    paint.setShader(radial(center, diagonal * .6f,
                           {withAlpha(mix(colors.bgCenter, colors.line, .08f * frame.low), alpha),
                            withAlpha(colors.bgEdge, alpha)},
                           {0.f, 1.f}));
    canvas.drawPaint(paint);
    // Faint perspective grid lines converging on the centre.
    SkPaint line;
    line.setAntiAlias(true);
    line.setStrokeWidth(std::max(unit, 1.f));
    line.setBlendMode(SkBlendMode::kPlus);
    line.setShader(radial(center, diagonal * .5f, {withAlpha(colors.line, 0.f), withAlpha(colors.line, alpha * .05f),
                                                   withAlpha(colors.line, alpha * .02f)},
                          {0.f, .3f, 1.f}));
    for (int ray = 0; ray < 24; ++ray)
        canvas.drawLine(center, polar(center, diagonal, float(ray) * 2.f * kPi / 24.f), line);
}

// A complete dial: rings, ticks, arcs, radial spectrum and waveform ring.
void drawDial(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, const AudioVisualizer& visualizer,
              int tMs, SkPoint center, float radius, float unit, float alpha, int spokes, bool full) {
    const float seconds = float(tMs) / 1000.f;
    const float line = std::max(1.4f * unit, .8f);
    const Pen thin(colors.line, line, alpha * .55f);
    const Pen bright(colors.bright, line * 1.4f, alpha * .8f);
    const Pen accent(colors.accent, line * 2.2f, alpha * (.5f + .5f * frame.pulse));

    // Concentric guide circles.
    for (const float k : {1.f, .86f, .62f, .38f, .2f}) {
        SkPathBuilder circle;
        circle.addCircle(center.x(), center.y(), radius * k);
        thin.path(canvas, circle.detach());
    }
    // Tick ring on the outside, slowly turning.
    thin.path(canvas, ticks(center, radius * 1.02f, full ? 180 : 90, 5.f * unit, 14.f * unit, 10, seconds * .05f));
    // Segmented arcs at their own speeds and directions; one thick accent arc.
    bright.path(canvas, segmentedRing(center, radius * .93f, 24, .6f, 0x11u, seconds * 14.f));
    thin.path(canvas, segmentedRing(center, radius * .74f, 36, .7f, 0x22u, -seconds * 22.f));
    bright.path(canvas, segmentedRing(center, radius * .5f, 12, .7f, 0x33u, seconds * 35.f * (1.f + frame.level)));
    {
        SkPathBuilder arc;
        arc.arcTo(circleBounds(center, radius * .81f), -seconds * 30.f, 40.f + 60.f * frame.low, true);
        accent.path(canvas, arc.detach());
    }

    // Radial spectrum: fine lines outward from the outer ring, mirrored left/right.
    const auto heights = displayHeights(frame.bands, spokes / 2, 1.f, visualizer.intensity);
    SkPathBuilder spectrum;
    for (int spoke = 0; spoke < spokes; ++spoke) {
        const int half = spokes / 2;
        const int band = spoke < half ? spoke : spokes - 1 - spoke;
        const float level = heights[std::size_t(band)];
        const float angle = kPi * .5f + float(spoke) * 2.f * kPi / float(spokes);
        spectrum.moveTo(polar(center, radius * 1.06f, angle));
        spectrum.lineTo(polar(center, radius * (1.08f + .42f * level), angle));
    }
    const Pen spectrumPen(mix(colors.line, colors.bright, .4f), line * (full ? 1.6f : 1.2f), alpha * .85f);
    spectrumPen.path(canvas, spectrum.detach());

    // Waveform ring.
    if (!frame.waveform.empty()) {
        SkPathBuilder wave;
        const int points = int(frame.waveform.size());
        const int steps = full ? 240 : 120;
        const auto sampleAt = [&](float along) {
            const float position = std::clamp(along, 0.f, 1.f) * float(points - 1);
            const int first = int(position);
            const int second = std::min(first + 1, points - 1);
            const float t = position - float(first);
            return frame.waveform[std::size_t(first)] * (1.f - t) + frame.waveform[std::size_t(second)] * t;
        };
        for (int step = 0; step <= steps; ++step) {
            const float along = float(step) / float(steps);
            // Cross-fade the last tenth into the start so the ring closes without a seam.
            const float blend = std::clamp((along - .9f) / .1f, 0.f, 1.f);
            const float value = sampleAt(along) * (1.f - blend) + sampleAt(along - .9f) * blend;
            const float r = radius * (.62f + .1f * value * std::min(visualizer.intensity, 2.f));
            const SkPoint p = polar(center, r, along * 2.f * kPi - kPi * .5f);
            step == 0 ? wave.moveTo(p) : wave.lineTo(p);
        }
        const Pen wavePen(colors.accent, line * 1.2f, alpha * (.45f + .4f * frame.level));
        wavePen.path(canvas, wave.detach());
    }
    // Crosshair.
    SkPathBuilder cross;
    const float c = radius * .12f;
    cross.moveTo(center.x() - c, center.y());
    cross.lineTo(center.x() + c, center.y());
    cross.moveTo(center.x(), center.y() - c);
    cross.lineTo(center.x(), center.y() + c);
    thin.path(canvas, cross.detach());
}

void drawSweep(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
               float radius, float unit, float alpha) {
    const float degrees = std::fmod(float(tMs) * .09f, 360.f);
    const std::vector<SkColor4f> stops{withAlpha(colors.line, 0.f), withAlpha(colors.line, 0.f),
                                       withAlpha(colors.line, alpha * .32f), withAlpha(colors.bright, alpha * .5f)};
    const std::vector<float> positions{0.f, .78f, .995f, 1.f};
    const SkGradient gradient({stops, positions, SkTileMode::kClamp}, SkGradient::Interpolation{});
    SkMatrix rotate = SkMatrix::RotateDeg(degrees, center);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(SkShaders::SweepGradient(center, gradient, &rotate));
    canvas.drawCircle(center, radius, paint);
    // Blips: fixed contacts that flare when the beam passes and fade after it.
    SkPaint blip;
    blip.setAntiAlias(true);
    blip.setBlendMode(SkBlendMode::kPlus);
    for (int index = 0; index < 14; ++index) {
        const float bearing = hash01(std::uint32_t(index), 0xb1u) * 360.f;
        const float distance = radius * (.2f + .75f * hash01(std::uint32_t(index), 0xb2u));
        const float since = std::fmod(degrees - bearing + 720.f, 360.f) / 360.f; // 0 just swept .. 1
        const float a = alpha * std::pow(1.f - since, 3.f) * (.6f + .6f * frame.level);
        if (a < .01f) continue;
        const SkPoint p = polar(center, distance, bearing * kPi / 180.f);
        const float r = 9.f * unit;
        blip.setShader(radial(p, r, {withAlpha(colors.bright, a), withAlpha(colors.accent, a * .5f),
                                     withAlpha(colors.accent, 0.f)},
                              {0.f, .3f, 1.f}));
        canvas.drawCircle(p, r, blip);
    }
}

// White streaks shooting outwards, strongest on beats.
void drawBursts(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
                float radius, float unit, float alpha) {
    const double clock = motionClock(tMs, frame, 1.f);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    forEachParticle(70, clock, .9f, .4f, 0xbe57u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float angle = h(1) * 2.f * kPi;
        const float start = radius * (.9f + .5f * p.age);
        const float length = (20.f + 70.f * h(2)) * unit * (.4f + 1.2f * frame.pulse);
        const float a = alpha * (1.f - p.age) * (.15f + .85f * frame.pulse) * (.4f + .6f * h(3));
        if (a < .01f) return;
        paint.setStrokeWidth((1.2f + 2.f * h(4)) * unit);
        paint.setColor4f(withAlpha(h(5) < .2f ? colors.accent : colors.bright, a));
        canvas.drawLine(polar(center, start, angle), polar(center, start + length, angle), paint);
    });
}

} // namespace

void drawHudRadar(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha) {
    const float unit = std::min(width / 1920.f, height / 1080.f);
    const auto colors = palette(visualizer.scheme);
    const SkPoint center{width * .5f, height * .5f};
    const float radius = 300.f * unit;

    if (visualizer.background) drawBackground(canvas, colors, frame, center, width, height, unit, alpha);

    SkAutoCanvasRestore camera(&canvas, true);
    canvas.concat(cameraMatrix(tMs, frame, center, unit, .02f, .5f, .3f));

    // Satellite dials either side, a little behind.
    const float satellite = radius * .32f;
    for (const float side : {-1.f, 1.f}) {
        const SkPoint at{center.x() + side * std::min(width * .33f, radius * 2.1f), center.y() + 30.f * unit};
        drawDial(canvas, colors, frame, visualizer, tMs + int(side * 3000.f), at, satellite, unit * .7f, alpha * .7f,
                 48, false);
    }
    if (visualizer.variant == VisualizerVariant::Sweep)
        drawSweep(canvas, colors, frame, tMs, center, radius * .93f, unit, alpha);
    drawDial(canvas, colors, frame, visualizer, tMs, center, radius, unit, alpha, 180, true);
    drawBursts(canvas, colors, frame, tMs, center, radius * 1.1f, unit, alpha);

    if (visualizer.cover) {
        drawCover(canvas, *visualizer.cover, center, radius * .36f, alpha);
        SkPaint ring;
        ring.setAntiAlias(true);
        ring.setStyle(SkPaint::kStroke_Style);
        ring.setStrokeWidth(2.f * unit);
        ring.setColor4f(withAlpha(colors.bright, alpha * .8f));
        canvas.drawCircle(center, radius * .36f, ring);
    } else {
        drawStarFlare(canvas, center, colors.line, unit, alpha * (.2f + .35f * frame.low + .4f * frame.pulse), tMs, .6f);
    }
    if (visualizer.progress)
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, radius * 1.6f, colors.line, colors.accent, unit,
                        alpha);
}

} // namespace subtitle::skia::viz
