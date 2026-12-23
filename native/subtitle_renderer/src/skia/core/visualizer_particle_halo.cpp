// Preset "particle_halo": a glowing centre (light flare, or the cover image)
// ringed by a halo of particle streaks that follows the spectrum, with particles
// streaming outwards (or swirling in a vortex), bursting on beats, over slowly
// turning radial light rays.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkMaskFilter.h"
#include "include/effects/SkImageFilters.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

constexpr int kHaloSpokes = 144;

struct Palette {
    SkColor4f bgCenter, bgEdge, particle, spark, flare;
};

Palette palette(const AudioVisualizer& visualizer) {
    switch (visualizer.scheme) {
    case VisualizerScheme::Custom: {
        const auto& [main, accent, ground] = visualizer.custom;
        return {ground, mix(ground, SkColor4f{0, 0, 0, 1}, .85f), main, mix(main, SkColor4f{1, 1, 1, 1}, .85f), accent};
    }
    case VisualizerScheme::Default: return {rgb(0x10224a), rgb(0x020309), rgb(0x52c8ff), rgb(0xffffff), rgb(0xffb46a)};
    case VisualizerScheme::Gold: return {rgb(0x3a2208), rgb(0x070402), rgb(0xffb43c), rgb(0xfff4d6), rgb(0xffd890)};
    case VisualizerScheme::Emerald: return {rgb(0x063a34), rgb(0x010605), rgb(0x3dffc2), rgb(0xeafff8), rgb(0x9dfbff)};
    case VisualizerScheme::Ruby: return {rgb(0x3c0718), rgb(0x080104), rgb(0xff4a6e), rgb(0xffe6ec), rgb(0xffa060)};
    case VisualizerScheme::Violet: return {rgb(0x24104e), rgb(0x04020b), rgb(0xa77bff), rgb(0xf2ecff), rgb(0x7fe0ff)};
    case VisualizerScheme::Rose: return {rgb(0x4a1236), rgb(0x0a0308), rgb(0xff86c0), rgb(0xfff2f8), rgb(0xffd0e6)};
    }
    return {};
}

void drawBackground(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint center,
                    float width, float height, float alpha) {
    SkPaint paint;
    const float diagonal = std::hypot(width, height);
    paint.setShader(radial(center, diagonal * .55f,
                           {withAlpha(mix(colors.bgCenter, colors.particle, .12f * frame.low), alpha),
                            withAlpha(colors.bgEdge, alpha)},
                           {0.f, 1.f}));
    canvas.drawPaint(paint);
}

// Radial light rays, like a radial blur of the centre, slowly turning.
void drawRays(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
              float reach, float alpha) {
    constexpr int kRays = 18;
    const float turn = float(tMs) * .000035f;
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(radial(center, reach,
                           {withAlpha(colors.particle, alpha * (.07f + .12f * frame.low)),
                            withAlpha(colors.particle, alpha * .025f), withAlpha(colors.particle, 0.f)},
                           {0.f, .45f, 1.f}));
    for (int ray = 0; ray < kRays; ++ray) {
        const float base = turn * (ray % 2 ? 1.f : -.7f) + float(ray) * 2.f * kPi / float(kRays)
                           + hash01(std::uint32_t(ray), 0x2a1u) * .2f;
        const float half = (.012f + .03f * hash01(std::uint32_t(ray), 0x55u)) * (1.f + .6f * frame.pulse);
        SkPathBuilder wedge;
        wedge.moveTo(center);
        wedge.lineTo(polar(center, reach, base - half));
        wedge.lineTo(polar(center, reach, base + half));
        wedge.close();
        canvas.drawPath(wedge.detach(), paint);
    }
}

// The spectrum halo: per spoke a short trail of particles pushed out by its band.
void drawHalo(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, const AudioVisualizer& visualizer,
              int tMs, SkPoint center, float radius, float unit, float alpha) {
    const auto heights = displayHeights(frame.bands, kHaloSpokes / 2, 1.f, visualizer.intensity);
    const float spin = float(tMs) * .00006f;
    SkPaint dot;
    dot.setAntiAlias(true);
    dot.setBlendMode(SkBlendMode::kPlus);
    for (int spoke = 0; spoke < kHaloSpokes; ++spoke) {
        // Mirror the spectrum left/right so the halo is symmetric, bass at the bottom.
        const int half = kHaloSpokes / 2;
        const int band = spoke < half ? spoke : kHaloSpokes - 1 - spoke;
        const float level = heights[std::size_t(band)];
        const float angle = kPi * .5f + spin + float(spoke) * 2.f * kPi / float(kHaloSpokes);
        const float jitter = hash01(std::uint32_t(spoke), 0x91u);
        const float reach = (16.f + 230.f * level) * unit;
        constexpr int kTrail = 6;
        for (int step = 0; step < kTrail; ++step) {
            const float along = float(step) / float(kTrail - 1);
            const float r = radius + reach * along;
            const float size = (2.6f - 1.6f * along + 1.2f * level) * unit * (.8f + .4f * jitter);
            const float a = alpha * (1.f - along * .75f) * (.35f + .65f * std::min(level * 1.4f, 1.f));
            const SkColor4f tint = mix(colors.particle, colors.spark, (1.f - along) * .6f * level);
            dot.setColor4f(withAlpha(tint, a));
            canvas.drawCircle(polar(center, r, angle), size, dot);
        }
    }
}

// Particles leaving the halo. Each lives one cycle of the motion clock; speed and
// brightness follow the loudness, a second set flares up on beats.
void drawParticles(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame,
                   const AudioVisualizer& visualizer, int tMs, SkPoint center, float radius, float reach, float unit,
                   float alpha) {
    const bool vortex = visualizer.variant == VisualizerVariant::Vortex;
    const double clock = motionClock(tMs, frame, 1.4f);
    const int count = int(std::round(360.f * std::clamp(visualizer.intensity, .5f, 2.f)));
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    const auto draw = [&](const Particle& p, float strength, float speedScale) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float start = h(1) * 2.f * kPi;
        const float travel = (reach - radius) * (.35f + .65f * h(2)) * speedScale;
        const float eased = 1.f - (1.f - p.age) * (1.f - p.age);
        const float r = radius + travel * eased;
        const float swirl = vortex ? (h(3) < .5f ? 1.f : .7f) * 2.2f * eased : 0.f;
        const float angle = start + swirl;
        const SkPoint pos = polar(center, r, angle);
        // The streak points back along the motion (radial, plus the swirl's tangent).
        const float back = (8.f + 30.f * frame.level + 40.f * frame.pulse) * unit * (1.f - p.age * .6f);
        const SkPoint tail = polar(center, std::max(r - back, radius), angle - (vortex ? back / std::max(r, 1.f) * 1.2f : 0.f));
        const float fade = std::sin(std::min(p.age * 1.25f, 1.f) * kPi) * (1.f - p.age * .4f);
        const float a = alpha * strength * fade * (.25f + .55f * h(4)) * (.55f + .7f * frame.level);
        if (a <= .003f) return;
        const SkColor4f tint = mix(colors.particle, h(5) < .2f ? colors.flare : colors.spark, h(6) * .7f);
        paint.setStrokeWidth((1.4f + 3.f * h(7) * h(7)) * unit);
        paint.setColor4f(withAlpha(tint, a));
        canvas.drawLine(tail, pos, paint);
    };
    forEachParticle(count, clock, 2.4f, .45f, 0x4a10u, [&](const Particle& p) { draw(p, 1.f, 1.f); });
    // Beat bursts: fast particles that only show while the pulse is up.
    if (frame.pulse > .02f) {
        forEachParticle(count / 2, clock * 1.8, 1.1f, .3f, 0xb757u,
                        [&](const Particle& p) { draw(p, frame.pulse * 1.3f, 1.35f); });
    }
}

void drawCore(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, const AudioVisualizer& visualizer,
              int tMs, SkPoint center, float radius, float unit, float alpha) {
    const float coreRadius = radius * .78f;
    SkPaint paint;
    paint.setAntiAlias(true);
    if (visualizer.cover) {
        drawCover(canvas, *visualizer.cover, center, coreRadius, alpha);
    } else {
        paint.setShader(radial(center, coreRadius,
                               {withAlpha(mix(colors.bgCenter, colors.particle, .35f), alpha),
                                withAlpha(colors.bgEdge, alpha * .95f)},
                               {0.f, 1.f}));
        canvas.drawCircle(center, coreRadius, paint);
        paint.setShader(nullptr);
    }
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeWidth(2.5f * unit);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setColor4f(withAlpha(colors.spark, alpha * (.45f + .45f * frame.pulse)));
    canvas.drawCircle(center, coreRadius, paint);
    paint.setStrokeWidth(8.f * unit);
    paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 6.f * unit));
    paint.setColor4f(withAlpha(colors.particle, alpha * (.35f + .4f * frame.low)));
    canvas.drawCircle(center, coreRadius, paint);
    if (!visualizer.cover)
        drawStarFlare(canvas, center, colors.flare, unit, alpha * (.55f + .45f * frame.low + .5f * frame.pulse), tMs, 1.1f);
}

} // namespace

void drawParticleHalo(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                      float width, float height, float alpha) {
    if (visualizer.variant == VisualizerVariant::Pulse) {
        drawDustPulse(canvas, visualizer, frame, tMs, width, height, alpha);
        return;
    }
    const float unit = std::min(width / 1920.f, height / 1080.f);
    const auto colors = palette(visualizer);
    const SkPoint center{width * .5f, height * .5f};
    const float radius = 190.f * unit;
    const float reach = std::hypot(width, height) * .55f;

    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stageFor(visualizer, center, width, height).matrix);
    if (visualizer.background) {
        drawBackground(canvas, colors, frame, center, width, height, alpha);
        drawRays(canvas, colors, frame, tMs, center, reach, alpha);
    }
    SkAutoCanvasRestore camera(&canvas, true);
    canvas.concat(cameraMatrix(tMs, frame, center, unit, .035f, .6f, .4f));
    drawParticles(canvas, colors, frame, visualizer, tMs, center, radius, reach, unit, alpha);
    drawHalo(canvas, colors, frame, visualizer, tMs, center, radius, unit, alpha);
    drawCore(canvas, colors, frame, visualizer, tMs, center, radius, unit, alpha);
    if (visualizer.progress)
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, radius * .78f + 10.f * unit, colors.spark,
                        colors.particle, unit, alpha);
}

} // namespace subtitle::skia::viz
