// Preset "twin_wave" (modelled on the TouchDesigner project "Audio visualization"):
// two thin white spectrum lines, one mirrored below the other, whose spikes grow
// denser towards the highs; a fading echo of the last frames trails behind them
// (TouchDesigner's feedback loop), the whole picture swells and tilts with the
// bass, sparks drift off the lines and a slowly turning cloud of points fills the
// background.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"

#include <algorithm>
#include <array>
#include <cmath>

namespace subtitle::skia::viz {
namespace {

constexpr int kPoints = 150;
constexpr int kEchoes = 5;      // frames kept by the feedback trail
constexpr int kEchoStepMs = 40; // spacing of the echoes

struct Palette {
    SkColor4f line, glow, cloud, bg;
};

Palette palette(VisualizerScheme scheme) {
    switch (scheme) {
    case VisualizerScheme::Default: return {rgb(0xffffff), rgb(0xcfe0ff), rgb(0x8aa2d8), rgb(0x000000)};
    case VisualizerScheme::Gold: return {rgb(0xfff4d8), rgb(0xffb43c), rgb(0xc08a3a), rgb(0x060300)};
    case VisualizerScheme::Emerald: return {rgb(0xe6fff4), rgb(0x3cf0b0), rgb(0x3aa884), rgb(0x000403)};
    case VisualizerScheme::Ruby: return {rgb(0xffe8e8), rgb(0xff4a5c), rgb(0xc04a5a), rgb(0x050001)};
    case VisualizerScheme::Violet: return {rgb(0xf2eaff), rgb(0xa070ff), rgb(0x7a66c8), rgb(0x020106)};
    case VisualizerScheme::Rose: return {rgb(0xffeaf6), rgb(0xff60c0), rgb(0xc05a9a), rgb(0x050104)};
    }
    return palette(VisualizerScheme::Default);
}

// Height of the spectrum line at each drawn point: the analysis bands, sharpened into
// separate spikes that get narrower and denser towards the highs (the right).
struct Spikes {
    std::array<float, kPoints> x{}, up{}, down{};
};

Spikes spikes(const VisualizerFrame& frame, int tMs, int rate, float left, float right, float amplitude,
              float intensity) {
    Spikes out;
    const int bands = int(frame.bands.size());
    float mean = 0.f;
    for (float v : frame.bands) mean += v;
    mean /= float(std::max(bands, 1));
    // Spike heights change about 24 times a second and blend between changes.
    (void)rate;
    const double ticks = double(std::max(tMs, 0)) * 24.0 / 1000.0;
    const std::uint32_t tick = std::uint32_t(ticks);
    const float blend = float(ticks - std::floor(ticks));
    const auto flicker = [&](int i, std::uint32_t salt) {
        const float a = std::pow(hash01(std::uint32_t(i), salt ^ tick), 3.f);
        const float b = std::pow(hash01(std::uint32_t(i), salt ^ (tick + 1u)), 3.f);
        return a + (b - a) * blend;
    };
    for (int i = 0; i < kPoints; ++i) {
        const float u = std::pow((float(i) + .5f) / float(kPoints), .55f);
        out.x[std::size_t(i)] = left + (right - left) * u;
        float base = 0.f;
        if (bands > 0) {
            const float f = u * float(bands - 1);
            const int b = int(f);
            const float t = f - float(b);
            base = frame.bands[std::size_t(b)] * (1.f - t) + frame.bands[std::size_t(std::min(b + 1, bands - 1))] * t;
        }
        // Fade in from the flat left end, then spikes whose height flickers per analysis frame.
        const float lead = std::clamp(u / .06f, 0.f, 1.f);
        // Only what stands above the average shows, and the highs stay smaller, as on a log spectrum.
        const float above = std::max(base - .55f * mean, 0.f) * 1.8f;
        const float shaped = std::pow(std::clamp(above * intensity, 0.f, 1.2f), 1.4f) * lead * (1.f - .6f * u);
        const float flick = flicker(i, 0x7a11u);
        const float flick2 = flicker(i, 0x7a12u);
        const float spread = .15f + .85f * std::sqrt(u); // the lows swell smoothly, the highs flicker
        out.up[std::size_t(i)] = amplitude * shaped * (1.f - spread + spread * flick);
        out.down[std::size_t(i)] = amplitude * shaped * (1.f - spread + spread * flick2) * .9f;
    }
    return out;
}

SkPath linePath(const Spikes& s, const std::array<float, kPoints>& h, float width, float baseline, float sign,
                float offset) {
    SkPathBuilder path;
    const float y0 = baseline + offset;
    path.moveTo(0, y0);
    path.lineTo(s.x[0], y0);
    for (int i = 0; i < kPoints; ++i) {
        const float x = s.x[std::size_t(i)];
        const float next = i + 1 < kPoints ? s.x[std::size_t(i + 1)] : width;
        path.lineTo(x, y0 + sign * h[std::size_t(i)]);
        // Back down between spikes, but not quite to the line where the lows swell.
        const float valley = std::min(h[std::size_t(i)], i + 1 < kPoints ? h[std::size_t(i + 1)] : 0.f) * .25f;
        path.lineTo((x + next) * .5f, y0 + sign * valley);
    }
    path.lineTo(width, y0);
    return path.detach();
}

void drawCloud(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
               float height, float unit, float alpha) {
    // Points on a turning sphere, pushed around by slow noise: the GPU particle backdrop.
    const double seconds = double(tMs) / 1000.0;
    const float spin = float(seconds * .05), tilt = .35f + .1f * float(std::sin(seconds * .07));
    const float radius = height * .62f;
    constexpr int kCloud = 1400;
    std::array<std::vector<SkPoint>, 4> buckets;
    for (int i = 0; i < kCloud; ++i) {
        const auto h = [i](std::uint32_t salt) { return hash01(std::uint32_t(i), 0xc10du ^ salt); };
        const float z0 = h(1) * 2.f - 1.f, a0 = h(2) * 2.f * kPi;
        const float ring = std::sqrt(std::max(1.f - z0 * z0, 0.f));
        const float wobble = 1.f + .12f * smoothNoise(seconds * .25 + double(h(3)) * 40.0, 900u + std::uint32_t(i % 97));
        float x = ring * std::cos(a0 + spin) * wobble, y = z0 * wobble, z = ring * std::sin(a0 + spin) * wobble;
        const float y2 = y * std::cos(tilt) - z * std::sin(tilt), z2 = y * std::sin(tilt) + z * std::cos(tilt);
        const float perspective = 1.f / (1.6f - .5f * z2);
        const SkPoint p{center.x() + x * radius * perspective, center.y() + y2 * radius * perspective};
        const int bucket = std::clamp(int((z2 * .5f + .5f) * 4.f), 0, 3);
        buckets[std::size_t(bucket)].push_back(p);
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    for (int b = 0; b < 4; ++b) {
        paint.setStrokeWidth((1.2f + .7f * float(b)) * unit);
        paint.setColor4f(withAlpha(colors.cloud, alpha * (.05f + .05f * float(b)) * (.6f + .9f * frame.level)));
        canvas.drawPoints(SkCanvas::kPoints_PointMode, buckets[std::size_t(b)], paint);
    }
}

void drawSparks(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float left,
                float right, float baseline, float amplitude, float unit, float alpha) {
    const double clock = motionClock(tMs, frame, 1.5f);
    forEachParticle(140, clock, 2.2f, .5f, 0x7d5au, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float u = std::pow(h(1), .7f);
        const float x = left + (right - left) * u + 30.f * unit * smoothNoise(double(p.age) * 3.0, p.seed);
        const float rise = amplitude * (.15f + 1.6f * p.age) * (h(2) < .5f ? -1.f : 1.f);
        const float fade = std::min(p.age / .1f, 1.f) * (1.f - p.age);
        drawHotDot(canvas, {x, baseline + rise}, (.8f + 1.4f * h(3)) * unit, colors.glow,
                   alpha * fade * (.25f + .75f * h(4)) * (.3f + frame.high + .4f * frame.pulse));
    });
}
} // namespace

void drawTwinWave(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha) {
    const auto colors = palette(visualizer.scheme);
    const float unit = std::min(width, height) / 1080.f;
    const SkPoint center{width * .5f, height * .5f};
    if (visualizer.background) {
        SkPaint bg;
        bg.setColor4f(withAlpha(colors.bg, alpha));
        canvas.drawPaint(bg);
        drawCloud(canvas, colors, frame, tMs, center, height, unit, alpha);
    }
    const float left = width * .18f, right = width * .97f, amplitude = height * .2f;
    const int rate = visualizer.features ? visualizer.features->rate : 120;

    SkAutoCanvasRestore restore(&canvas, true);
    // TouchDesigner scales and turns the finished picture with the bass.
    const float bass = std::clamp(frame.low, 0.f, 1.f);
    canvas.translate(center.x(), center.y());
    canvas.rotate((bass - .35f) * 2.f);
    canvas.scale(1.f + .1f * bass, 1.f + .1f * bass);
    canvas.translate(-center.x(), -center.y());

    BloomLayer bloom(canvas, unit, .45f + .3f * frame.pulse, 1.2f, withAlpha(colors.glow, .4f));
    // The echo trail, oldest first: earlier frames, dimmer, softer and pushed outwards.
    for (int echo = kEchoes; echo >= 1; --echo) {
        if (!visualizer.features) break;
        const int past = tMs - echo * kEchoStepMs;
        if (past < visualizer.startMs) continue;
        const VisualizerFrame then = sampleVisualizerFrame(*visualizer.features, double(past - visualizer.startMs));
        const Spikes s = spikes(then, past, rate, left, right, amplitude, visualizer.intensity);
        SkAutoCanvasRestore grow(&canvas, true);
        const float scale = 1.f + .002f * float(echo) * (1.f + then.low);
        canvas.translate(center.x(), center.y());
        canvas.scale(scale, scale);
        canvas.translate(-center.x(), -center.y());
        const float a = alpha * std::pow(.6f, float(echo)) * .4f;
        strokeHot(canvas, linePath(s, s.up, width, center.y(), -1.f, -3.f * unit), colors.glow, 1.6f * unit, a, .2f);
        strokeHot(canvas, linePath(s, s.down, width, center.y(), 1.f, 3.f * unit), colors.glow, 1.6f * unit, a, .2f);
    }
    const Spikes now = spikes(frame, tMs, rate, left, right, amplitude, visualizer.intensity);
    strokeHot(canvas, linePath(now, now.up, width, center.y(), -1.f, -3.f * unit), colors.line, 1.6f * unit, alpha,
              .8f);
    strokeHot(canvas, linePath(now, now.down, width, center.y(), 1.f, 3.f * unit), colors.line, 1.6f * unit, alpha,
              .8f);
    drawSparks(canvas, colors, frame, tMs, left, right, center.y(), amplitude, unit, alpha);
    bloom.finish();
    if (visualizer.cover) {
        // The cover sits on the flat left end of the lines, in a thin white ring.
        const SkPoint at{left * .5f, center.y()};
        const float r = std::min(height * .085f, left * .4f);
        SkPaint disc;
        disc.setAntiAlias(true);
        disc.setColor4f(withAlpha(colors.bg, alpha));
        canvas.drawCircle(at, r * 1.08f, disc);
        drawCover(canvas, *visualizer.cover, at, r, alpha);
        SkPathBuilder ring;
        ring.addCircle(at.x(), at.y(), r * 1.08f);
        strokeHot(canvas, ring.detach(), colors.line, 1.6f * unit, alpha * (.8f + .2f * frame.pulse), .8f);
    }
    if (visualizer.progress) {
        canvas.restore();
        canvas.save();
        drawProgressBar(canvas, progressAt(visualizer, tMs), width * .05f, width * .95f, height * .93f,
                        withAlpha(colors.line, .35f), colors.glow, unit, alpha * .8f);
    }
}

} // namespace subtitle::skia::viz
