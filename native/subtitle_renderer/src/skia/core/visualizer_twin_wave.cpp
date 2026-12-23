// Preset "twin_wave" (modelled on the TouchDesigner project "Audio visualization"):
// two thin glowing spectrum lines across the frame, one mirrored below the other,
// smooth on the lows and spiky towards the highs; a fading, bluer echo of the last
// frames trails behind them (TouchDesigner's feedback loop), the whole picture
// swells and tilts with the bass, a spray of sparks hangs around the lines and
// faint wisps of particle smoke drift through the dark.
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
    SkColor4f line, glow, echo, cloud, bg;
};

Palette palette(const AudioVisualizer& visualizer) {
    switch (visualizer.scheme) {
    case VisualizerScheme::Custom: {
        const auto& [main, accent, ground] = visualizer.custom;
        return {main, mix(main, accent, .5f), accent, mix(accent, SkColor4f{.6f, .6f, .65f, 1}, .6f), ground};
    }
    // The look of the TouchDesigner recording: a magenta line, violet glow, blue echoes.
    case VisualizerScheme::Default:
        return {rgb(0xff5ad0), rgb(0xc060ff), rgb(0x5a4cff), rgb(0x7f9cc0), rgb(0x000000)};
    case VisualizerScheme::Gold: return {rgb(0xffd890), rgb(0xffa030), rgb(0xff5a28), rgb(0xb09070), rgb(0x060300)};
    case VisualizerScheme::Emerald:
        return {rgb(0x80ffd0), rgb(0x30e0a0), rgb(0x2c8cff), rgb(0x70b0a0), rgb(0x000403)};
    case VisualizerScheme::Ruby: return {rgb(0xff6070), rgb(0xff2a48), rgb(0xa030ff), rgb(0xb07080), rgb(0x050001)};
    case VisualizerScheme::Violet: return {rgb(0xd8b0ff), rgb(0x9a60ff), rgb(0x4058ff), rgb(0x8a80c8), rgb(0x020106)};
    case VisualizerScheme::Rose: return {rgb(0xffa0dc), rgb(0xff50b8), rgb(0xff3060), rgb(0xc08aa8), rgb(0x050104)};
    }
    return {};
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
    const double seconds = double(std::max(tMs, 0)) / 1000.0;
    for (int i = 0; i < kPoints; ++i) {
        const float u = (float(i) + .5f) / float(kPoints);
        out.x[std::size_t(i)] = left + (right - left) * u;
        float base = 0.f;
        if (bands > 0) {
            const float f = std::pow(u, 1.25f) * float(bands - 1);
            const int b = int(f);
            const float t = f - float(b);
            base = frame.bands[std::size_t(b)] * (1.f - t) + frame.bands[std::size_t(std::min(b + 1, bands - 1))] * t;
        }
        // The left third only ripples gently with the lows; further right, single spikes
        // stand out where a band rises well above the average, and flicker frame to frame.
        const float calm = std::clamp((u - .2f) / .25f, 0.f, 1.f);
        const float ripple = amplitude * .07f * base
            * (.55f + .45f * std::sin(u * 38.f + float(seconds) * 2.3f)) * intensity;
        const float above = std::max(base - .9f * mean, 0.f) * 2.4f;
        const float shaped = std::pow(std::clamp(above * intensity, 0.f, 1.2f), 1.6f);
        const float flick = std::pow(flicker(i, 0x7a11u), 1.3f);
        const float flick2 = std::pow(flicker(i, 0x7a12u), 1.3f);
        const float spike = amplitude * shaped * (.15f + .85f * flick);
        const float spike2 = amplitude * shaped * (.15f + .85f * flick2) * .9f;
        out.up[std::size_t(i)] = ripple * (1.f - calm) + std::max(spike, ripple * .5f) * calm;
        out.down[std::size_t(i)] = ripple * .8f * (1.f - calm) + std::max(spike2, ripple * .4f) * calm;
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

void drawWisps(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float width,
               float height, float unit, float alpha) {
    // Long, faint trails of particle smoke curling slowly through the dark.
    const double seconds = double(tMs) / 1000.0;
    constexpr int kWisps = 7, kSteps = 90;
    SkPaint line;
    line.setAntiAlias(true);
    line.setStyle(SkPaint::kStroke_Style);
    line.setBlendMode(SkBlendMode::kPlus);
    SkPaint dots(line);
    dots.setStrokeCap(SkPaint::kRound_Cap);
    std::vector<SkPoint> grains;
    for (int wisp = 0; wisp < kWisps; ++wisp) {
        const auto h = [wisp](std::uint32_t salt) { return hash01(std::uint32_t(wisp), 0x3157u ^ salt); };
        SkPathBuilder path;
        grains.clear();
        const float x0 = width * (h(1) * 1.2f - .1f), y0 = height * (h(2) * 1.1f - .05f);
        const float heading = h(3) * 2.f * kPi + float(seconds) * .02f * (h(4) - .5f);
        const float length = width * (.35f + .45f * h(5));
        for (int k = 0; k <= kSteps; ++k) {
            const float t = float(k) / float(kSteps);
            const float bend = 1.4f * smoothNoise(double(t) * 1.6 + seconds * .05, 600u + std::uint32_t(wisp));
            const float a = heading + bend;
            const SkPoint p{x0 + std::cos(a) * length * t, y0 + std::sin(a) * length * t * .6f};
            k == 0 ? path.moveTo(p) : path.lineTo(p);
            const float scatter = (6.f + 26.f * t) * unit;
            for (int g = 0; g < 2; ++g) {
                const float r1 = hash01(std::uint32_t(wisp * 1000 + k * 2 + g), 0x9e11u) - .5f;
                const float r2 = hash01(std::uint32_t(wisp * 1000 + k * 2 + g), 0x9e12u) - .5f;
                grains.push_back({p.x() + r1 * scatter, p.y() + r2 * scatter});
            }
        }
        const float strength = alpha * (.05f + .06f * h(6)) * (.7f + .6f * frame.level);
        line.setStrokeWidth((1.f + 1.5f * h(7)) * unit);
        line.setColor4f(withAlpha(colors.cloud, strength));
        canvas.drawPath(path.detach(), line);
        dots.setStrokeWidth(1.4f * unit);
        dots.setColor4f(withAlpha(colors.cloud, strength * 1.4f));
        canvas.drawPoints(SkCanvas::kPoints_PointMode, grains, dots);
    }
}

void drawSparks(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float width,
                float baseline, float amplitude, float unit, float alpha) {
    const double clock = motionClock(tMs, frame, 1.5f);
    forEachParticle(700, clock, 2.f, .5f, 0x7d5au, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        // Clustered around a third of the way across, thinning out to both sides.
        const float u = std::clamp(.38f + (h(1) + h(2) + h(7) - 1.5f) * .45f, 0.f, 1.f);
        const float x = width * u + 40.f * unit * smoothNoise(double(p.age) * 2.0, p.seed);
        const float spread = amplitude * (.05f + .3f * p.age) * (h(3) - .5f) * 2.f;
        const float fade = std::min(p.age / .1f, 1.f) * (1.f - p.age);
        drawHotDot(canvas, {x, baseline + spread}, (.6f + 1.f * h(4)) * unit, mix(colors.line, colors.glow, h(5)),
                   alpha * fade * (.3f + .7f * h(6)) * (.4f + frame.level + .4f * frame.pulse));
    });
}
} // namespace

void drawTwinWave(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha) {
    const auto colors = palette(visualizer);
    const float unit = std::min(width, height) / 1080.f;
    const SkPoint center{width * .5f, height * .5f};
    if (visualizer.background) {
        SkPaint bg;
        bg.setColor4f(withAlpha(colors.bg, alpha));
        canvas.drawPaint(bg);
    }
    if (visualizer.decor) drawWisps(canvas, colors, frame, tMs, width, height, unit, alpha);
    const float left = 0.f, right = width, amplitude = height * .26f;
    const int rate = visualizer.features ? visualizer.features->rate : 120;

    SkAutoCanvasRestore restore(&canvas, true);
    canvas.concat(stageFor(visualizer, center, width, height).matrix);
    // TouchDesigner scales and turns the finished picture with the bass.
    const float bass = std::clamp(frame.low, 0.f, 1.f);
    canvas.translate(center.x(), center.y());
    if (visualizer.decor) canvas.rotate((bass - .35f) * 2.f);
    canvas.scale(1.f + .1f * bass, 1.f + .1f * bass);
    canvas.translate(-center.x(), -center.y());

    BloomLayer bloom(canvas, unit, .9f + .3f * frame.pulse, 1.2f, withAlpha(colors.line, .8f));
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
        // The feedback stretches older frames vertically, so their spikes stand taller.
        canvas.translate(0, center.y());
        canvas.scale(1.f, 1.f + .08f * float(echo));
        canvas.translate(0, -center.y());
        const float a = alpha * std::pow(.62f, float(echo)) * .5f;
        strokeHot(canvas, linePath(s, s.up, width, center.y(), -1.f, -3.f * unit), colors.echo, 2.f * unit, a, .15f);
        strokeHot(canvas, linePath(s, s.down, width, center.y(), 1.f, 3.f * unit), colors.echo, 2.f * unit, a, .15f);
    }
    const Spikes now = spikes(frame, tMs, rate, left, right, amplitude, visualizer.intensity);
    strokeHot(canvas, linePath(now, now.up, width, center.y(), -1.f, -3.f * unit), colors.line, 3.f * unit, alpha,
              .45f);
    strokeHot(canvas, linePath(now, now.down, width, center.y(), 1.f, 3.f * unit), colors.line, 3.f * unit, alpha,
              .45f);
    if (visualizer.decor) drawSparks(canvas, colors, frame, tMs, width, center.y(), amplitude, unit, alpha);
    bloom.finish();
    if (visualizer.cover) {
        // The cover sits on the quiet left end of the lines, in a thin ring.
        const SkPoint at{width * .09f, center.y()};
        const float r = height * .085f;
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
