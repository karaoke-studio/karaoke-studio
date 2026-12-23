// Preset "particle_halo", shape "pulse": not modelled on a template. Stardust is thrown out
// only where a note sounds - the bass at the bottom, rising in pitch up both sides - and the
// louder the note the further its dust flies, so the cloud's outline is the spectrum of the
// last second. Between notes there is only the still ring. Beats flash the star in the middle
// and send a thin wave through the dust.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"

#include <algorithm>
#include <array>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0x46b8ff), rgb(0xffa04d), rgb(0x0f2350), rgb(0x020309)};

constexpr int kBands = 44; // on either side
constexpr float kStep = kPi / float(kBands);
constexpr double kSlotMs = 1000.0 / 60.0;
constexpr float kLife = 1.9f;

float angleOf(float band, float side) { return kPi * .5f + side * (band + .5f) * kStep; }

SkColor4f dustColor(const PulsePalette& colors, float pitch) {
    return pitch < .45f ? mix(colors.b, colors.a, pitch / .45f) : mix(colors.a, SkColor4f{.86f, .84f, 1.f, 1.f}, (pitch - .45f));
}
} // namespace

void drawDustPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame&, int tMs, float width,
                   float height, float alpha) {
    const auto colors = pulsePalette(visualizer, kOwn);
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs), seconds = now / 1000.0;
    const float unit = std::min(width, height) / 1080.f, diagonal = std::hypot(width, height);
    const Rhythm beat = rhythmAt(features, now);
    const SkPoint center{width * .5f, height * .5f};
    const float radius = 172.f * unit * (1.f + .05f * beat.punch - .035f * beat.inhale);
    const float reach = 400.f * unit * std::min(visualizer.intensity, 1.5f);

    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stageFor(visualizer, center, width, height).matrix);
    SkPaint paint;
    if (visualizer.background) {
        paint.setShader(radial(center, diagonal * .56f,
                               {withAlpha(mix(colors.bgOuter, colors.bgInner, .8f + .2f * beat.energy), alpha),
                                withAlpha(mix(colors.bgOuter, colors.bgInner, .4f), alpha), withAlpha(colors.bgOuter, alpha)},
                               {0.f, .45f, 1.f}));
        canvas.drawPaint(paint);
        // Two faint clouds, so the ground is not empty.
        paint.setBlendMode(SkBlendMode::kPlus);
        for (const float side : {0.f, kPi}) {
            const float orbit = float(seconds) * .07f + side + .6f;
            const SkPoint at{center.x() + std::cos(orbit) * width * .36f, center.y() + std::sin(orbit) * height * .34f};
            const SkColor4f tint = side == 0.f ? colors.a : colors.b;
            const float glow = alpha * (.07f + .06f * beat.energy);
            paint.setShader(radial(at, height * .7f, {withAlpha(tint, glow), withAlpha(tint, glow * .4f), withAlpha(tint, 0.f)},
                                   {0.f, .4f, 1.f}));
            canvas.drawPaint(paint);
        }
    }
    paint = SkPaint();
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    // Far stars, drifting outwards a notch per beat.
    if (visualizer.decor) forEachParticle(170, seconds * .035 + double(beat.turns) * .018, 1.f, .4f, 0x90d3u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float r = radius * 1.2f + diagonal * .52f * std::pow(h(1), .7f) + diagonal * .10f * p.age;
        paint.setColor4f(withAlpha(mix(colors.a, kWhite, .6f), alpha * std::sin(p.age * kPi) * (.12f + .5f * h(2) * h(2))));
        canvas.drawCircle(polar(center, r, h(3) * 2.f * kPi), (.8f + 1.4f * h(4)) * unit, paint);
    });

    // Points sorted by size, colour and brightness, so thousands of grains take a few draws.
    constexpr int kTones = 5, kLevels = 5, kSizes = 3;
    std::array<std::vector<SkPoint>, std::size_t(kTones * kLevels * kSizes)> grains;
    const NoteMap notes(features, kBands, 50.f, 4200.f);
    const auto newest = std::int64_t(std::floor(now / kSlotMs));
    for (std::int64_t slot = newest; slot >= 0; --slot) {
        const float age = float((now - double(slot) * kSlotMs) / 1000.0);
        if (age > kLife) break;
        const auto levels = notes.at(double(slot) * kSlotMs);
        for (int band = 0; band < kBands; ++band) {
            const float level = std::min(levels[std::size_t(band)], 1.f);
            if (level < .08f) continue;
            const float pitch = float(band) / float(kBands - 1);
            const std::uint32_t seed = std::uint32_t(slot) * 0x9e3779b1u ^ std::uint32_t(band) * 0x85ebca6bu;
            const float wanted = 1.5f + 9.f * level;
            const int count = int(wanted) + (hash01(seed, 91) < wanted - std::floor(wanted) ? 1 : 0);
            for (int grain = 0; grain < 2 * count; ++grain) { // every other one on the left
                const auto h = [&](std::uint32_t salt) { return hash01(seed + std::uint32_t(grain) * 0x51edu, salt); };
                const float life = kLife * (.45f + .55f * h(1)), x = age / life;
                if (x >= 1.f) continue;
                // Thrown hard, soon slowed: grains gather where their note's loudness carries them.
                const float far = reach * std::pow(level, .8f) * (.12f + .88f * std::pow(h(2), .6f));
                const float out = far * (1.f - std::exp(-5.2f * age)) + 26.f * unit * age;
                // Thickest along the note's own line, thinning out to the sides; the air stirs it.
                const float aside = (h(4) + h(7) + h(8) - 1.5f) * (1.f + 1.3f * x);
                const float sway = 1.6f * kStep * x * smoothNoise(seconds * .35 + double(out / (170.f * unit)) + double(pitch) * 9.0, 55u);
                const float angle = angleOf(float(band) + aside, 1.f) + sway;
                const float side = grain % 2 ? -1.f : 1.f;
                const float bright = std::min(x / .03f, 1.f) * std::pow(1.f - x, .85f) * (.45f + .55f * level) * (.45f + .6f * h(5));
                const int shade = std::min(int(std::ceil(bright * kLevels - .3f)), kLevels) - 1;
                if (shade < 0) continue;
                const int size = h(6) < .66f ? 0 : h(6) < .92f ? 1 : 2;
                const int tone = std::min(int(pitch * kTones), kTones - 1);
                auto& into = grains[std::size_t((tone * kLevels + shade) * kSizes + size)];
                const SkPoint at = polar(center, radius + 5.f * unit + out, angle);
                into.push_back({center.x() + side * (at.x() - center.x()), at.y()});
            }
        }
    }

    // The glow each note throws on the air around it.
    {
        const auto levels = notes.at(now, 6);
        const auto stop = [&](int band) {
            const float level = levels[std::size_t(std::clamp(band, 0, kBands - 1))];
            return withAlpha(dustColor(colors, float(band) / float(kBands - 1)), alpha * std::min(1.4f * level, 1.f) * .55f);
        };
        std::vector<SkColor4f> stops; // clockwise from the bottom: up the left side, down the right
        for (int band = 0; band < kBands; ++band) stops.push_back(stop(band));
        for (int band = kBands - 1; band >= 0; --band) stops.push_back(stop(band));
        const SkMatrix local = SkMatrix::RotateDeg(90.f, center);
        const auto fan = SkShaders::SweepGradient(center, SkGradient({stops, {}, SkTileMode::kRepeat}, {}), &local);
        const float edge = radius / (radius + reach * 1.25f);
        SkPaint glow;
        glow.setBlendMode(SkBlendMode::kPlus);
        glow.setShader(SkShaders::Blend(SkBlendMode::kModulate, fan,
                                        radial(center, radius + reach * 1.25f,
                                               {withAlpha(kWhite, 0.f), withAlpha(kWhite, 0.f), kWhite, withAlpha(kWhite, .3f), withAlpha(kWhite, 0.f)},
                                               {0.f, edge * .97f, edge, edge + (1.f - edge) * .4f, 1.f})));
        canvas.drawCircle(center, radius + reach * 1.25f, glow);
    }
    {
        BloomLayer bloom(canvas, unit, .6f + .35f * beat.punch, 1.3f);
        // This very moment, as needles standing on the ring.
        const auto levels = notes.at(now, 2);
        LightMap needles(5, 5);
        for (int band = 0; band < kBands; ++band) {
            const float level = levels[std::size_t(band)];
            if (level < .05f) continue;
            for (const float side : {1.f, -1.f}) {
                const float angle = angleOf(float(band), side), foot = kStep * .32f;
                if (SkPathBuilder* into = needles.at(float(band) / float(kBands - 1), .3f + level))
                    into->moveTo(polar(center, radius, angle - foot)).lineTo(polar(center, radius + reach * .8f * level, angle))
                        .lineTo(polar(center, radius, angle + foot)).close();
            }
        }
        needles.forEach([&](float pitch, float brightness, const SkPath& path) {
            paint.setColor4f(withAlpha(dustColor(colors, pitch), alpha * brightness * .6f));
            canvas.drawPath(path, paint);
        });

        SkPaint dot;
        dot.setAntiAlias(true);
        dot.setBlendMode(SkBlendMode::kPlus);
        dot.setStyle(SkPaint::kStroke_Style);
        dot.setStrokeCap(SkPaint::kRound_Cap);
        for (int tone = 0; tone < kTones; ++tone)
            for (int shade = 0; shade < kLevels; ++shade)
                for (int size = 0; size < kSizes; ++size) {
                    const auto& points = grains[std::size_t((tone * kLevels + shade) * kSizes + size)];
                    if (points.empty()) continue;
                    const float bright = float(shade + 1) / float(kLevels);
                    dot.setStrokeWidth((2.6f + 2.6f * float(size)) * unit);
                    dot.setColor4f(withAlpha(mix(dustColor(colors, (float(tone) + .5f) / float(kTones)), kWhite, .55f * bright * bright),
                                             alpha * bright));
                    canvas.drawPoints(SkCanvas::kPoints_PointMode, points, dot);
                }

        forEachRecentBeat(features, now, .9f, [&](const VisualizerBeat& hit, int) {
            const float x = (float(seconds) - hit.seconds) / (hit.bar ? .9f : .6f);
            if (x >= 1.f || (!hit.bar && hit.strength < .4f)) return;
            SkPathBuilder wave;
            wave.addCircle(center.x(), center.y(), radius + reach * (hit.bar ? 1.5f : 1.f) * (1.f - std::pow(1.f - x, 2.4f)));
            strokeHot(canvas, wave.detach(), hit.bar ? colors.b : colors.a, (hit.bar ? 3.f : 2.f) * unit,
                      alpha * hit.strength * std::pow(1.f - x, 1.8f) * (.35f + .65f * beat.energy) * .8f, .4f, 1.5f * unit);
        });
        SkPathBuilder ring;
        ring.addCircle(center.x(), center.y(), radius);
        strokeHot(canvas, ring.detach(), mix(colors.a, kWhite, .2f), (2.4f + 3.f * beat.punch) * unit,
                  alpha * (.65f + .35f * beat.punch), .85f);
        if (!visualizer.cover) {
            SkPaint core;
            core.setBlendMode(SkBlendMode::kPlus);
            const float light = alpha * (.3f + .2f * beat.energy + .5f * beat.punch);
            core.setShader(radial(center, radius, {withAlpha(mix(colors.b, kWhite, .75f), light), withAlpha(colors.b, light * .35f),
                                                   withAlpha(colors.b, 0.f)}, {0.f, .22f, .95f}));
            canvas.drawCircle(center, radius, core);
        }
    }
    if (visualizer.cover) drawCover(canvas, *visualizer.cover, center, radius * .93f, alpha);
    else drawStarFlare(canvas, center, colors.b, unit, alpha * (.35f + .2f * beat.energy + .75f * beat.punch), tMs, 1.f);
    if (visualizer.progress)
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, radius * .84f, withAlpha(colors.a, .3f), colors.b, unit, alpha);
}

} // namespace subtitle::skia::viz
