// Preset "neon_ring", shape "pulse": not modelled on a template. A plain ring
// out of which only the notes that are sounding grow, as faceted crystals. The ring lives on the
// song's beat grid - it draws in just before a beat, bursts on it, and throws
// out a shock wave shaped like the spectrum of that very moment. Verses sit
// back, choruses open up.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};

struct Palette {
    SkColor4f a, b, bgInner, bgOuter; // two contrasting lights over a near-black ground
};

Palette palette(VisualizerScheme scheme) {
    switch (scheme) {
    case VisualizerScheme::Default: return {rgb(0x1fd2ff), rgb(0x9a4bff), rgb(0x141a45), rgb(0x04050f)};
    case VisualizerScheme::Gold: return {rgb(0xffa51f), rgb(0xff3d14), rgb(0x3a1c10), rgb(0x0a0503)};
    case VisualizerScheme::Emerald: return {rgb(0x2dffa6), rgb(0x18a8ff), rgb(0x0c3338), rgb(0x03090b)};
    case VisualizerScheme::Ruby: return {rgb(0xff9a3c), rgb(0xff2a6d), rgb(0x3b1030), rgb(0x0b040b)};
    case VisualizerScheme::Violet: return {rgb(0xb06bff), rgb(0x3f7bff), rgb(0x24144e), rgb(0x070410)};
    case VisualizerScheme::Rose: return {rgb(0xff6ec7), rgb(0xff9f7a), rgb(0x42163a), rgb(0x0d050d)};
    }
    return palette(VisualizerScheme::Default);
}

// The two colours alternating around the circle.
sk_sp<SkShader> aroundRing(SkPoint center, SkColor4f a, SkColor4f b, float turn, float alpha) {
    const std::vector<SkColor4f> colors{withAlpha(a, alpha), withAlpha(b, alpha), withAlpha(a, alpha),
                                        withAlpha(b, alpha), withAlpha(a, alpha), withAlpha(b, alpha),
                                        withAlpha(a, alpha)};
    const SkMatrix local = SkMatrix::RotateDeg(turn * 180.f / kPi, center);
    return SkShaders::SweepGradient(center, SkGradient({colors, {}, SkTileMode::kRepeat}, {}), &local);
}

constexpr int kBands = 48;          // from the bass at the top down to the treble at the bottom...
constexpr int kSpikes = 2 * kBands; // ...on both sides alike
constexpr float kLowHz = 50.f, kHighHz = 1900.f;

float valueAt(const std::vector<float>& hz, const std::vector<float>& values, float f) {
    const auto next = std::upper_bound(hz.begin(), hz.end(), f);
    if (next == hz.begin()) return values.front();
    if (next == hz.end()) return values.back();
    const std::size_t j = std::size_t(next - hz.begin());
    return values[j - 1] + (values[j] - values[j - 1]) * (f - hz[j - 1]) / std::max(hz[j] - hz[j - 1], 1e-3f);
}

// One value per band out of a spectrum, each measured mostly against what that band reaches
// over the song: a melody shows beside the bass.
std::vector<float> bandRow(const LinearSpectrum& source, const std::vector<float>& values) {
    std::vector<float> out(std::size_t(kBands), 0.f), peaks(std::size_t(kBands), 0.f);
    if (source.hz.size() < 2 || values.size() != source.hz.size()) return out;
    for (int i = 0; i < kBands; ++i) {
        for (int k = -2; k <= 2; ++k) {
            const float f = kLowHz * std::pow(kHighHz / kLowHz, (float(i) + .25f * float(k)) / float(kBands - 1));
            out[std::size_t(i)] = std::max(out[std::size_t(i)], valueAt(source.hz, values, f));
            peaks[std::size_t(i)] = std::max(peaks[std::size_t(i)], valueAt(source.hz, source.peaks, f));
        }
    }
    const float loudest = std::max(*std::max_element(peaks.begin(), peaks.end()), .01f);
    for (int i = 0; i < kBands; ++i)
        out[std::size_t(i)] /= std::pow(std::max(peaks[std::size_t(i)], .02f * loudest), .75f) * std::pow(loudest, .25f);
    return out;
}

// What is sounding, and nothing else. The slow spectrum tells neighbouring notes apart, the fast
// one tells when they are struck: a band needs both. Whatever half of the bands do at the moment
// counts as silence, so the ring lies flat except where a note stands out of the mix.
std::vector<float> soundingBands(const VisualizerFeatures& features, double audioMs) {
    std::vector<float> out(std::size_t(kBands), 0.f);
    for (int back = 0; back < 3; ++back) {
        const double at = audioMs - 28.0 * back;
        const auto notes = bandRow(features.spectrum, spectrumAt(features.spectrum, at));
        const auto struck = bandRow(features.snap, spectrumAt(features.snap, at + 50.0));
        std::vector<float> level(std::size_t(kBands), 0.f);
        for (std::size_t i = 0; i < level.size(); ++i) level[i] = std::sqrt(notes[i] * struck[i]);
        std::vector<float> ordered = level;
        std::nth_element(ordered.begin(), ordered.begin() + kBands / 2, ordered.end());
        const float floor = 1.1f * ordered[std::size_t(kBands / 2)];
        const float fallen = std::exp(-.35f * float(back));
        for (std::size_t i = 0; i < level.size(); ++i)
            out[i] = std::max(out[i], fallen * std::min(std::pow(std::max(level[i] - floor, 0.f), 1.15f) * 1.25f, 1.1f));
    }
    // Every note is a small cluster: a tall crystal with a shorter one leaning on either side.
    std::vector<float> clustered = out;
    for (int i = 0; i < kBands; ++i)
        for (const int beside : {i - 1, i + 1})
            if (beside >= 0 && beside < kBands)
                clustered[std::size_t(i)] = std::max(clustered[std::size_t(i)], .45f * out[std::size_t(beside)]);
    return clustered;
}

float spikeLevel(const std::vector<float>& bands, int spike) {
    return bands[std::size_t(spike < kBands ? spike : kSpikes - 1 - spike)];
}

constexpr float kStep = 2.f * kPi / float(kSpikes);

// The ring's outline: a point per sounding band, the bare circle everywhere else.
SkPath starOutline(const std::vector<float>& segment, SkPoint center, float radius, float height, float rotation) {
    SkPathBuilder path;
    for (int i = 0; i < kSpikes; ++i) {
        const float a = rotation + float(i) * kStep;
        const SkPoint notch = polar(center, radius, a);
        i == 0 ? path.moveTo(notch) : path.lineTo(notch);
        path.lineTo(polar(center, radius + height * spikeLevel(segment, i), a + kStep * .5f));
    }
    path.close();
    return path.detach();
}

// The same levels as one soft, closed ripple.
SkPath rippleOutline(const std::vector<float>& segment, SkPoint center, float radius, float height, float rotation) {
    const auto at = [&](int i) {
        const int spike = (i % kSpikes + kSpikes) % kSpikes;
        return polar(center, radius + height * spikeLevel(segment, spike), rotation + (float(i) + .5f) * kStep);
    };
    const auto between = [](SkPoint p, SkPoint q) { return SkPoint{(p.x() + q.x()) * .5f, (p.y() + q.y()) * .5f}; };
    SkPathBuilder path;
    path.moveTo(between(at(-1), at(0)));
    for (int i = 0; i < kSpikes; ++i) path.quadTo(at(i), between(at(i), at(i + 1)));
    path.close();
    return path.detach();
}

void drawBackground(SkCanvas& canvas, const Palette& colors, const Rhythm& beat, double seconds, SkPoint center,
                    float width, float height, float alpha, bool base) {
    SkPaint paint;
    const float reach = std::hypot(width, height) * .5f;
    if (base) {
        paint.setShader(radial(center, reach * 1.05f,
                               {withAlpha(mix(colors.bgOuter, colors.bgInner, .55f + .45f * beat.energy), alpha),
                                withAlpha(mix(colors.bgOuter, colors.bgInner, .45f), alpha),
                                withAlpha(colors.bgOuter, alpha)},
                               {0.f, .45f, 1.f}));
        canvas.drawPaint(paint);
    }
    // Two clouds of light circle each other and swell with the beat.
    paint.setBlendMode(SkBlendMode::kPlus);
    const float orbit = float(seconds) * .11f + beat.turns * .12f;
    const float glow = alpha * (.10f + .10f * beat.energy + .12f * beat.punch);
    for (const float side : {0.f, kPi}) {
        const SkPoint at{center.x() + std::cos(orbit + side) * width * .33f,
                         center.y() + std::sin(orbit + side) * height * .30f};
        const SkColor4f tint = side == 0.f ? colors.a : colors.b;
        paint.setShader(radial(at, height * .75f,
                               {withAlpha(tint, glow), withAlpha(tint, glow * .35f), withAlpha(tint, 0.f)},
                               {0.f, .4f, 1.f}));
        canvas.drawPaint(paint);
    }
}

// Light thrown outward between the spikes, brightest behind the loudest.
void drawRays(SkCanvas& canvas, const Palette& colors, const std::vector<float>& segment, const Rhythm& beat,
              SkPoint center, float radius, float reach, float rotation, float alpha) {
    std::vector<SkColor4f> stops;
    for (int i = 0; i < kSpikes; ++i) {
        const float v = std::min(spikeLevel(segment, i), 1.2f);
        const SkColor4f tint = mix(colors.b, colors.a, std::clamp(v, 0.f, 1.f));
        stops.push_back(withAlpha(tint, 0.f));
        stops.push_back(withAlpha(tint, alpha * v * v * (.22f + .3f * beat.punch)));
    }
    stops.push_back(stops.front());
    const SkMatrix local = SkMatrix::RotateDeg(rotation * 180.f / kPi, center);
    const auto fan = SkShaders::SweepGradient(center, SkGradient({stops, {}, SkTileMode::kRepeat}, {}), &local);
    const auto falloff = radial(center, reach,
                                {withAlpha(kWhite, 0.f), withAlpha(kWhite, 0.f), kWhite, withAlpha(kWhite, .3f),
                                 withAlpha(kWhite, 0.f)},
                                {0.f, .6f * radius / reach, 1.1f * radius / reach, .6f, 1.f});
    SkPaint paint;
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(SkShaders::Blend(SkBlendMode::kModulate, fan, falloff));
    canvas.drawPaint(paint);
}

// Streaks rushing past the camera; every beat shoves them forward.
void drawWarp(SkCanvas& canvas, const Palette& colors, const Rhythm& beat, double seconds, SkPoint center,
              float radius, float reach, float unit, float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setBlendMode(SkBlendMode::kPlus);
    const double clock = seconds * .16 + double(beat.turns) * .34;
    forEachParticle(150, clock, 2.4f, .5f, 0x77a9u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float angle = h(1) * 2.f * kPi;
        const float from = radius * (.95f + .35f * h(2)) + reach * p.age * p.age * (.5f + .7f * h(3));
        const float length = (4.f + (18.f + 150.f * beat.punch) * p.age * (.4f + h(4))) * unit;
        const float fade = std::min(p.age / .15f, 1.f) * std::min((1.f - p.age) / .2f, 1.f);
        paint.setStrokeWidth((.9f + 2.2f * p.age * h(5)) * unit);
        paint.setColor4f(withAlpha(mix(h(6) < .5f ? colors.a : colors.b, kWhite, .45f),
                                   alpha * fade * (.25f + .5f * h(7)) * (.5f + .5f * beat.energy)));
        canvas.drawLine(polar(center, from, angle), polar(center, from + length, angle), paint);
    });
}

// Every beat leaves its own spectrum behind as a ring of light racing outwards.
void drawShockWaves(SkCanvas& canvas, const Palette& colors, const VisualizerFeatures& features, double audioMs,
                    SkPoint center, float radius, float height, float rotation, float unit, float alpha) {
    const float now = float(audioMs / 1000.0);
    forEachRecentBeat(features, audioMs, 1.1f, [&](const VisualizerBeat& beat, int index) {
        const float life = beat.bar ? 1.1f : .8f, x = (now - beat.seconds) / life;
        if (x >= 1.f || (!beat.bar && beat.strength < .45f)) return;
        const float energy = energyAt(features, audioMs);
        const auto segment = soundingBands(features, double(beat.seconds) * 1000.0 + 40.0);
        const float out = 1.f - std::pow(1.f - x, 2.6f);
        const float r = radius * (1.05f + (beat.bar ? 1.75f : 1.1f) * out);
        const float fade = std::pow(1.f - x, 1.7f) * std::min(x / .05f, 1.f);
        const float strength = alpha * fade * beat.strength * (.35f + .65f * energy) * (beat.bar ? .85f : .45f);
        const SkColor4f tint = beat.bar ? colors.a : colors.b;
        // A swell of light with a sharp front...
        const float thick = (beat.bar ? 150.f : 90.f) * unit * (.5f + .5f * out);
        SkPaint swell;
        swell.setBlendMode(SkBlendMode::kPlus);
        swell.setShader(radial(center, r, {withAlpha(tint, 0.f), withAlpha(tint, 0.f), withAlpha(tint, strength * .10f),
                                           withAlpha(mix(tint, kWhite, .3f), strength * .42f)},
                               {0.f, std::max(1.f - thick / r, 0.f), 1.f - .25f * thick / r, 1.f}));
        swell.setAntiAlias(true);
        canvas.drawCircle(center, r, swell);
        // ...and the crystals of that moment riding on it.
        const SkPath ring = rippleOutline(segment, center, r, height * .5f * (1.f - .3f * out),
                                          rotation + .25f * out * (index % 2 ? 1.f : -1.f));
        strokeHot(canvas, ring, tint, (beat.bar ? 5.f : 3.5f) * unit, strength * .7f, 0.f, 2.5f * unit);
    });
}

// Splinters knocked off the star on every beat: fast at first, then drifting.
void drawBursts(SkCanvas& canvas, const Palette& colors, const VisualizerFeatures& features, double audioMs,
                SkPoint center, float radius, float reach, float unit, float alpha) {
    const float now = float(audioMs / 1000.0);
    constexpr float kLife = 1.7f;
    forEachRecentBeat(features, audioMs, kLife, [&](const VisualizerBeat& beat, int index) {
        const float t = now - beat.seconds;
        const float energy = energyAt(features, double(beat.seconds) * 1000.0 + 400.0);
        const int count = int((10.f + 38.f * beat.strength * (beat.bar ? 1.6f : 1.f)) * (.25f + .75f * energy));
        for (int i = 0; i < count; ++i) {
            const std::uint32_t seed = std::uint32_t(index) * 0x9e3779b1u ^ (std::uint32_t(i) * 0x85ebca6bu);
            const auto h = [&](std::uint32_t salt) { return hash01(seed, salt); };
            const float x = t / (kLife * (.55f + .45f * h(1)));
            if (x >= 1.f) continue;
            const float angle = h(2) * 2.f * kPi + .25f * t * (h(3) - .5f);
            const float flown = (1.f - std::exp(-3.4f * t)) * (.12f + .5f * h(4) * h(4)) + .05f * t;
            Shard shard;
            shard.seed = seed;
            shard.triangle = h(5) < .55f;
            shard.face = 1.5f;
            shard.center = polar(center, radius * (1.f + .15f * h(6)) + reach * flown, angle);
            shard.size = (7.f + 34.f * h(7) * h(7) * h(7)) * unit * (1.f + .5f * t);
            shard.turn = h(8) * 2.f * kPi + 5.f * (h(9) - .5f) * (1.f - std::exp(-2.f * t)) * 2.f;
            shard.tilt = h(10) * 2.f * kPi + t * (2.f + 4.f * h(11));
            shard.alpha = alpha * std::pow(1.f - x, 1.4f) * std::min(t / .03f, 1.f) * (.6f + .5f * h(12));
            drawShard(canvas, shard, mix(h(13) < .5f ? colors.a : colors.b, kWhite, .25f),
                      h(13) < .5f ? colors.a : colors.b);
        }
    });
}

void drawCrystals(SkCanvas& canvas, const Palette& colors, const std::vector<float>& segment, const Rhythm& beat,
                  SkPoint center, float radius, float height, float rotation, float turn, float unit, float alpha) {
    // Two facets per crystal, one lit and one in shade, on both sides of the ring.
    SkPathBuilder lit, shaded, edges;
    for (int i = 0; i < kSpikes; ++i) {
        const float a = rotation + float(i) * kStep, middle = a + kStep * .5f;
        const float h = height * spikeLevel(segment, i);
        if (h < 2.f * unit) continue;
        const SkPoint left = polar(center, radius, a), right = polar(center, radius, a + kStep);
        for (const float side : {1.f, -.42f}) {
            const SkPoint tip = polar(center, std::max(radius + side * h, radius * .45f), middle);
            const SkPoint foot = polar(center, radius, middle);
            // The light comes from the upper left, wherever the star has turned.
            const bool leftLit = std::cos(middle - kPi * .5f + kPi * .75f) * side > 0.f;
            (leftLit ? lit : shaded).moveTo(left).lineTo(tip).lineTo(foot).close();
            (leftLit ? shaded : lit).moveTo(right).lineTo(tip).lineTo(foot).close();
            edges.moveTo(left).lineTo(tip).lineTo(right);
            if (h > 22.f * unit) edges.moveTo(foot).lineTo(tip);
        }
    }
    const float glow = 1.f + .5f * beat.punch;
    SkPaint fill;
    fill.setAntiAlias(true);
    fill.setBlendMode(SkBlendMode::kPlus);
    fill.setShader(aroundRing(center, colors.a, colors.b, turn, alpha * .13f * glow));
    canvas.drawPath(shaded.detach(), fill);
    fill.setShader(aroundRing(center, colors.a, colors.b, turn, alpha * .42f * glow));
    const SkPath litPath = lit.detach();
    canvas.drawPath(litPath, fill);
    // The points catch the most light.
    fill.setShader(radial(center, radius + height, {withAlpha(kWhite, 0.f), withAlpha(kWhite, 0.f),
                                                    withAlpha(kWhite, alpha * .5f)},
                          {0.f, (radius + 70.f * unit) / (radius + height), 1.f}));
    canvas.drawPath(litPath, fill);
    SkPaint line;
    line.setAntiAlias(true);
    line.setStyle(SkPaint::kStroke_Style);
    line.setStrokeJoin(SkPaint::kMiter_Join);
    line.setBlendMode(SkBlendMode::kPlus);
    line.setStrokeWidth(1.7f * unit);
    line.setShader(aroundRing(center, mix(colors.a, kWhite, .2f), mix(colors.b, kWhite, .2f), turn, alpha * .9f));
    const SkPath edgePath = edges.detach();
    canvas.drawPath(edgePath, line);
    SkPathBuilder base;
    base.addCircle(center.x(), center.y(), radius);
    strokeHot(canvas, base.detach(), mix(colors.a, colors.b, .5f), (2.f + 2.5f * beat.punch) * unit,
              alpha * (.6f + .4f * beat.punch), .9f);
}

// Afterimages: where the star stood a few hundredths of a second ago, blown up a little.
void drawEchoes(SkCanvas& canvas, const Palette& colors, const VisualizerFeatures& features, double audioMs,
                SkPoint center, float radius, float height, float rotation, float unit, float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    // Only the crystals leave a trail; the middle stays clear.
    SkAutoCanvasRestore restore(&canvas, true);
    SkPathBuilder middle;
    middle.addCircle(center.x(), center.y(), radius);
    canvas.clipPath(middle.detach(), SkClipOp::kDifference, true);
    for (int k = 1; k <= 5; ++k) {
        const auto segment = soundingBands(features, audioMs - 55.0 * k);
        const float grown = 1.f + .09f * float(k);
        const SkPath star = starOutline(segment, center, radius, height * grown, rotation - .022f * float(k));
        const SkColor4f tint = mix(colors.a, colors.b, float(k) / 5.f);
        paint.setColor4f(withAlpha(tint, alpha * .13f * std::pow(.78f, float(k))));
        canvas.drawPath(star, paint);
    }
}

// The sound itself, bent into a closed inner line.
void drawWaveRing(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, const Rhythm& beat,
                  SkPoint center, float radius, float rotation, float unit, float alpha) {
    const int points = int(frame.waveform.size());
    if (points < 4) return;
    SkPathBuilder path;
    const int total = 2 * points;
    const auto at = [&](int i) {
        const int j = ((i % total) + total) % total;
        // Forwards and back again, so the ends meet.
        const float v = frame.waveform[std::size_t(j < points ? j : total - 1 - j)];
        return polar(center, radius + v * (14.f + 20.f * beat.punch) * unit, rotation + float(j) / float(total) * 2.f * kPi);
    };
    const auto between = [](SkPoint p, SkPoint q) { return SkPoint{(p.x() + q.x()) * .5f, (p.y() + q.y()) * .5f}; };
    path.moveTo(between(at(-1), at(0)));
    for (int i = 0; i < total; ++i) path.quadTo(at(i), between(at(i), at(i + 1)));
    path.close();
    strokeHot(canvas, path.detach(), colors.a, 2.f * unit, alpha * .8f, .5f);
}

// A dial inside the star that ticks round against it, one notch per beat.
void drawDial(SkCanvas& canvas, const Palette& colors, const Rhythm& beat, SkPoint center, float radius, float unit,
              float alpha) {
    constexpr int kTicks = 72;
    SkPathBuilder small, large;
    const float turn = -beat.turns * 2.f * kPi / float(kTicks) * 3.f;
    for (int i = 0; i < kTicks; ++i) {
        const float a = turn + float(i) / float(kTicks) * 2.f * kPi;
        SkPathBuilder& into = i % 6 == 0 ? large : small;
        into.moveTo(polar(center, radius, a));
        into.lineTo(polar(center, radius - (i % 6 == 0 ? 20.f : 8.f) * unit, a));
    }
    strokeHot(canvas, small.detach(), mix(colors.a, colors.b, .5f), 2.f * unit, alpha * .55f, .2f);
    strokeHot(canvas, large.detach(), colors.a, 3.5f * unit, alpha * (.6f + .4f * beat.punch), .6f);
}
} // namespace

void drawNeonPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                   float width, float height, float alpha) {
    const auto colors = palette(visualizer.scheme);
    const auto& features = *visualizer.features;
    const double audioMs = double(tMs - visualizer.startMs), seconds = audioMs / 1000.0;
    const float unit = std::min(width, height) / 1080.f;
    const float diagonal = std::hypot(width, height);
    const SkPoint center{width * .5f, height * .5f};
    const Rhythm beat = rhythmAt(features, audioMs);

    drawBackground(canvas, colors, beat, seconds, center, width, height, alpha, visualizer.background);

    // Drawn in before the beat, thrown open on it.
    const float radius = 268.f * unit * (.88f + .12f * beat.energy) * (1.f + .055f * beat.punch - .04f * beat.inhale);
    // The height belongs to the sound alone: beats move the ring, not the spectrum.
    const float spikes = 225.f * unit * std::min(visualizer.intensity, 1.35f);
    // Every pitch keeps its place, or the ring could not be read; the dial and the colours turn.
    const float rotation = -kPi * .5f + .02f * smoothNoise(seconds * .2, 34u);
    const float colorTurn = float(seconds) * .25f + beat.turns * .3f;
    const auto segment = soundingBands(features, audioMs);

    {
        SkAutoCanvasRestore restore(&canvas, true);
        SkMatrix camera = SkMatrix::Translate(center.x() + 5.f * unit * smoothNoise(seconds * .3, 31u),
                                              center.y() + 4.f * unit * smoothNoise(seconds * .27, 32u));
        camera.preRotate(1.2f * smoothNoise(seconds * .16, 33u));
        const float zoom = 1.f + .035f * beat.punch - .012f * beat.inhale;
        camera.preScale(zoom, zoom);
        camera.preTranslate(-center.x(), -center.y());
        canvas.concat(camera);

        drawRays(canvas, colors, segment, beat, center, radius, diagonal * .56f, rotation, alpha);
        drawWarp(canvas, colors, beat, seconds, center, radius, diagonal * .5f, unit, alpha);
        if (visualizer.cover) drawCover(canvas, *visualizer.cover, center, radius * .56f, alpha);
        LensLayer lens(canvas, tMs, center, unit, alpha * (.05f + .4f * beat.punch), 0.f);
        {
            BloomLayer bloom(canvas, unit, .55f + .4f * beat.punch, 1.6f);
            drawShockWaves(canvas, colors, features, audioMs, center, radius, spikes, rotation, unit, alpha);
            drawBursts(canvas, colors, features, audioMs, center, radius, diagonal, unit, alpha);
            drawEchoes(canvas, colors, features, audioMs, center, radius, spikes, rotation, unit, alpha);
            drawCrystals(canvas, colors, segment, beat, center, radius, spikes, rotation, colorTurn, unit, alpha);
            drawWaveRing(canvas, colors, frame, beat, center, radius * .7f, rotation, unit, alpha);
            drawDial(canvas, colors, beat, center, radius * .6f, unit, alpha);
        }
        lens.finish();
    }
    if (visualizer.progress) {
        drawProgressBar(canvas, progressAt(visualizer, tMs), width * .03f, width * .97f, height * .935f,
                        mix(colors.a, kWhite, .5f), colors.a, unit, alpha);
    }
}

} // namespace subtitle::skia::viz
