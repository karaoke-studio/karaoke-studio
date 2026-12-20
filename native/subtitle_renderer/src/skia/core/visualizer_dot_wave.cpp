// Preset "dot_wave": a dark centre disc ringed by a spectrum of rays (or dot
// columns), a waveform line running across the whole frame, orbiting comets
// and drifting bokeh over a diagonal gradient.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkImageFilters.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

struct Palette {
    SkColor4f bgFrom, bgTo, ring, glow, accent;
};

Palette palette(VisualizerScheme scheme) {
    switch (scheme) {
    case VisualizerScheme::Default: return {rgb(0xd8157c), rgb(0x3420a2), rgb(0xffffff), rgb(0xff7ad2), rgb(0x55e4ff)};
    case VisualizerScheme::Gold: return {rgb(0xe8961c), rgb(0x6e1e10), rgb(0xfff6e0), rgb(0xffc45c), rgb(0xfff0a0)};
    case VisualizerScheme::Emerald: return {rgb(0x0fae96), rgb(0x0c2c6a), rgb(0xeafffa), rgb(0x66ffd6), rgb(0x9feeff)};
    case VisualizerScheme::Ruby: return {rgb(0xdc1f3a), rgb(0x420d58), rgb(0xfff0f0), rgb(0xff7484), rgb(0xffbfd0)};
    case VisualizerScheme::Violet: return {rgb(0x8638f8), rgb(0x18145c), rgb(0xf5f0ff), rgb(0xc29aff), rgb(0x80d2ff)};
    case VisualizerScheme::Rose: return {rgb(0xff68a6), rgb(0x763eae), rgb(0xfff5fa), rgb(0xffaed6), rgb(0xffe2f2)};
    }
    return palette(VisualizerScheme::Default);
}

void drawBackground(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint center,
                    float width, float height, float alpha) {
    SkPaint paint;
    paint.setShader(linear({width * .2f, 0.f}, {width * .8f, height},
                           {withAlpha(colors.bgFrom, alpha), withAlpha(mix(colors.bgFrom, colors.bgTo, .55f), alpha),
                            withAlpha(colors.bgTo, alpha)},
                           {0.f, .5f, 1.f}));
    canvas.drawPaint(paint);
    const float diagonal = std::hypot(width, height);
    paint.setShader(radial(center, diagonal * .45f,
                           {withAlpha(colors.glow, alpha * (.10f + .10f * frame.low)), withAlpha(colors.glow, 0.f)},
                           {0.f, 1.f}));
    paint.setBlendMode(SkBlendMode::kPlus);
    canvas.drawPaint(paint);
    // Vignette.
    paint.setBlendMode(SkBlendMode::kSrcOver);
    paint.setShader(radial(center, diagonal * .62f,
                           {SkColor4f{0, 0, 0, 0}, SkColor4f{0, 0, 0, 0}, SkColor4f{0, 0, 0, .42f * alpha}},
                           {0.f, .55f, 1.f}));
    canvas.drawPaint(paint);
}

// Soft discs (and a few small diamonds) drifting upwards; positions wrap around the frame.
void drawBokeh(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float width,
               float height, float unit, float alpha) {
    const double clock = motionClock(tMs, frame, .8f);
    const float margin = 40.f * unit;
    const float spanX = width + 2.f * margin, spanY = height + 2.f * margin;
    const auto wrap = [](double value, float span) {
        const double m = std::fmod(value, double(span));
        return float(m < 0 ? m + span : m);
    };
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    constexpr int kBokeh = 56;
    for (int index = 0; index < kBokeh; ++index) {
        const auto h = [index](std::uint32_t salt) { return hash01(std::uint32_t(index), 0xb0c3u ^ salt); };
        const float vx = (h(4) - .5f) * 14.f * unit, vy = -(6.f + 26.f * h(3)) * unit;
        const float sway = 10.f * unit * std::sin(float(clock) * (.4f + .5f * h(10)) + h(11) * 6.28f);
        const float x = wrap(double(h(1) * spanX) + double(vx) * clock + double(sway), spanX) - margin;
        const float y = wrap(double(h(2) * spanY) + double(vy) * clock, spanY) - margin;
        const float size = (3.f + 20.f * h(5) * h(5)) * unit;
        const float twinkle = .6f + .4f * std::sin(float(clock) * (1.f + 2.f * h(7)) + h(8) * 6.28f);
        const float a = alpha * (.12f + .36f * h(6)) * twinkle * (.7f + .5f * frame.high);
        const SkColor4f tint = h(12) < .35f ? colors.accent : mix(colors.ring, colors.glow, h(13));
        if (h(9) < .22f) {
            // Small rotated square.
            paint.setShader(nullptr);
            paint.setColor4f(withAlpha(tint, a * 1.2f));
            SkAutoCanvasRestore restore(&canvas, true);
            canvas.translate(x, y);
            canvas.rotate(float(clock) * 30.f * (h(14) - .5f) + h(15) * 90.f);
            const float side = size * .55f;
            canvas.drawRect(SkRect::MakeLTRB(-side, -side, side, side), paint);
            continue;
        }
        paint.setShader(radial({x, y}, size, {withAlpha(tint, a), withAlpha(tint, a * .55f), withAlpha(tint, 0.f)},
                               {0.f, .6f, 1.f}));
        canvas.drawCircle(x, y, size, paint);
    }
}

float waveformAt(const std::vector<float>& waveform, float position) {
    if (waveform.empty()) return 0.f;
    position = std::clamp(position, 0.f, float(waveform.size() - 1));
    const int first = int(position);
    const int second = std::min(first + 1, int(waveform.size()) - 1);
    const float t = position - float(first);
    return waveform[std::size_t(first)] + (waveform[std::size_t(second)] - waveform[std::size_t(first)]) * t;
}

// The waveform is strongest beside the disc and settles to a flat line at both edges.
void drawWaveLine(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint center, float width,
                  float unit, float alpha, float flash, float intensity) {
    const float half = width * .5f;
    const float amplitude = 150.f * unit * intensity * (.35f + .9f * frame.level);
    constexpr int kSteps = 420; // per side
    const float last = float(std::max(int(frame.waveform.size()) - 1, 0));
    SkPathBuilder line;
    for (int side = -1; side <= 1; side += 2) {
        for (int step = 0; step <= kSteps; ++step) {
            const float d = float(step) / float(kSteps);
            const float envelope = std::pow(1.f - d, 1.35f);
            // Four back-and-forth passes over the analysed window give the line a finer texture.
            const float pass = d * 4.f, phase = pass - std::floor(pass);
            const float sample = waveformAt(frame.waveform, (int(pass) % 2 ? 1.f - phase : phase) * last);
            const SkPoint p{center.x() + float(side) * d * half, center.y() - float(side) * amplitude * envelope * sample};
            step == 0 ? line.moveTo(p) : line.lineTo(p);
        }
    }
    NeonColors neon{colors.ring, colors.glow, colors.glow};
    drawNeon(canvas, line.detach(), nullptr, neon, unit, alpha * .9f, flash, .7f);
}

void drawRays(SkCanvas& canvas, const Palette& colors, const std::vector<float>& heights, SkPoint center,
              float radius, float unit, float alpha, float flash) {
    const int bands = int(heights.size());
    SkPathBuilder rays;
    SkPathBuilder dots;
    rays.addCircle(center.x(), center.y(), radius + 2.f * unit);
    for (int spike = 0; spike < 2 * bands; ++spike) {
        const int band = spike < bands ? spike : 2 * bands - 1 - spike;
        const float offset = (float(band) + .5f) / float(bands) * kPi;
        const float angle = -kPi * .5f + (spike < bands ? offset : -offset);
        const float length = std::max(heights[std::size_t(band)], 2.f * unit);
        const SkPoint from = polar(center, radius + 8.f * unit, angle);
        const SkPoint to = polar(center, radius + 8.f * unit + length, angle);
        rays.moveTo(from);
        rays.lineTo(to);
        const SkPoint tip = polar(center, radius + 15.f * unit + length, angle);
        dots.addCircle(tip.x(), tip.y(), 2.6f * unit);
    }
    NeonColors neon{colors.ring, colors.glow, colors.glow};
    drawNeon(canvas, rays.detach(), nullptr, neon, unit, alpha, flash, .8f);
    const SkPath dotPath = dots.detach();
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setColor4f(withAlpha(colors.glow, alpha * .6f));
    paint.setImageFilter(SkImageFilters::Blur(4.f * unit, 4.f * unit, SkTileMode::kDecal, nullptr));
    canvas.drawPath(dotPath, paint);
    paint.setImageFilter(nullptr);
    paint.setBlendMode(SkBlendMode::kSrcOver);
    paint.setColor4f(withAlpha(colors.ring, alpha * (.85f + .15f * flash)));
    canvas.drawPath(dotPath, paint);
}

void drawDotColumns(SkCanvas& canvas, const Palette& colors, const std::vector<float>& heights, SkPoint center,
                    float radius, float unit, float alpha, float flash) {
    const int bands = int(heights.size());
    const float pitch = 8.f * unit, dot = 2.4f * unit;
    SkPaint paint;
    paint.setAntiAlias(true);
    SkPaint glow = paint;
    glow.setBlendMode(SkBlendMode::kPlus);
    glow.setImageFilter(SkImageFilters::Blur(4.f * unit, 4.f * unit, SkTileMode::kDecal, nullptr));
    // Dots fade outwards; one path per ring keeps the draw count independent of the band count.
    const int rings = std::max(1, int(std::ceil(*std::max_element(heights.begin(), heights.end()) / pitch)) + 1);
    for (int ring = 0; ring < rings; ++ring) {
        SkPathBuilder path;
        for (int spike = 0; spike < 2 * bands; ++spike) {
            const int band = spike < bands ? spike : 2 * bands - 1 - spike;
            if (float(ring) * pitch > heights[std::size_t(band)] && ring > 0) continue;
            const float offset = (float(band) + .5f) / float(bands) * kPi;
            const float angle = -kPi * .5f + (spike < bands ? offset : -offset);
            const SkPoint p = polar(center, radius + 10.f * unit + float(ring) * pitch, angle);
            path.addCircle(p.x(), p.y(), dot);
        }
        const SkPath dots = path.detach();
        const float fade = 1.f - .7f * float(ring) / float(rings);
        glow.setColor4f(withAlpha(colors.glow, alpha * .5f * fade));
        canvas.drawPath(dots, glow);
        paint.setColor4f(withAlpha(mix(colors.ring, colors.glow, float(ring) / float(rings)),
                                   alpha * fade * (.8f + .2f * flash)));
        canvas.drawPath(dots, paint);
    }
}

// Bright arcs orbiting the ring, each with a fading tail.
void drawComets(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
                float radius, float unit, float alpha) {
    const double clock = motionClock(tMs, frame, 2.f);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setBlendMode(SkBlendMode::kPlus);
    struct Comet {
        float radius, speed, sweep, width, strength;
    };
    const Comet comets[] = {{radius + 30.f * unit, 1.1f, 1.25f, 3.2f * unit, 1.f},
                            {radius + 48.f * unit, -.7f, .9f, 2.f * unit, .55f}};
    constexpr int kSegments = 24;
    for (const auto& comet : comets) {
        const float head = float(std::fmod(clock * double(comet.speed), 2.0 * double(kPi)));
        const SkRect oval = SkRect::MakeLTRB(center.x() - comet.radius, center.y() - comet.radius,
                                             center.x() + comet.radius, center.y() + comet.radius);
        for (int segment = 0; segment < kSegments; ++segment) {
            const float t0 = float(segment) / float(kSegments), t1 = float(segment + 1) / float(kSegments);
            const float direction = comet.speed > 0.f ? -1.f : 1.f; // the tail trails behind the head
            const float a0 = head + direction * comet.sweep * t0, a1 = head + direction * comet.sweep * t1;
            const float fade = (1.f - t0) * (1.f - t0);
            paint.setStrokeWidth(comet.width * (1.f - .6f * t0));
            paint.setColor4f(withAlpha(colors.accent, alpha * comet.strength * fade * (.7f + .3f * frame.level)));
            const float start = std::min(a0, a1) * 180.f / kPi, sweep = std::abs(a1 - a0) * 180.f / kPi;
            SkPathBuilder arc;
            arc.arcTo(oval, start, sweep, true);
            canvas.drawPath(arc.detach(), paint);
        }
        // Glowing head.
        const SkPoint tip = polar(center, comet.radius, head);
        SkPaint glow;
        glow.setAntiAlias(true);
        glow.setBlendMode(SkBlendMode::kPlus);
        glow.setShader(radial(tip, 16.f * unit, {withAlpha(SkColor4f{1, 1, 1, 1}, alpha * comet.strength * .8f),
                                                 withAlpha(colors.accent, alpha * comet.strength * .4f),
                                                 withAlpha(colors.accent, 0.f)},
                              {0.f, .3f, 1.f}));
        canvas.drawCircle(tip, 16.f * unit, glow);
    }
}

void drawDisc(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint center, float radius,
              float unit, float alpha, float flash, const SkImage* cover) {
    SkPaint paint;
    paint.setAntiAlias(true);
    // Halo behind the disc.
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(radial(center, radius * 1.9f,
                           {withAlpha(colors.glow, alpha * (.18f + .25f * frame.low)), withAlpha(colors.glow, 0.f)},
                           {.45f, 1.f}));
    canvas.drawCircle(center, radius * 1.9f, paint);
    paint.setBlendMode(SkBlendMode::kSrcOver);
    paint.setShader(radial(center, radius, {withAlpha(rgb(0x1a0d24), alpha), withAlpha(rgb(0x050308), alpha)},
                           {0.f, 1.f}));
    canvas.drawCircle(center, radius - 4.f * unit, paint);
    if (cover) drawCover(canvas, *cover, center, radius - 4.f * unit, alpha);
    paint.setShader(nullptr);
    paint.setStyle(SkPaint::kStroke_Style);
    SkPathBuilder rim;
    rim.addCircle(center.x(), center.y(), radius - 4.f * unit);
    NeonColors neon{colors.ring, colors.glow, colors.glow};
    drawNeon(canvas, rim.detach(), nullptr, neon, unit, alpha * .8f, flash, .6f);
}
} // namespace

void drawDotWave(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                 float width, float height, float alpha) {
    const auto colors = palette(visualizer.scheme);
    const float unit = std::min(width, height) / 1080.f;
    const SkPoint center{width * .5f, height * .5f};
    const float flash = std::clamp(frame.pulse, 0.f, 1.f);
    if (visualizer.background) drawBackground(canvas, colors, frame, center, width, height, alpha);
    drawBokeh(canvas, colors, frame, tMs, width, height, unit, alpha);

    SkAutoCanvasRestore restore(&canvas, true);
    canvas.concat(cameraMatrix(tMs, frame, center, unit, .03f, 8.f, .5f));
    const float radius = 165.f * unit * (1.f + .04f * flash);
    drawWaveLine(canvas, colors, frame, center, width, unit, alpha, flash, visualizer.intensity);
    const bool dots = visualizer.variant == VisualizerVariant::DotRing;
    const auto heights = displayHeights(frame.bands, dots ? 30 : 36, (dots ? 105.f : 125.f) * unit, visualizer.intensity);
    if (dots)
        drawDotColumns(canvas, colors, heights, center, radius, unit, alpha, flash);
    else
        drawRays(canvas, colors, heights, center, radius, unit, alpha, flash);
    drawComets(canvas, colors, frame, tMs, center, radius, unit, alpha);
    drawDisc(canvas, colors, frame, center, radius, unit, alpha, flash, visualizer.cover.get());
    if (visualizer.progress)
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, radius - 16.f * unit, colors.ring, colors.accent,
                        unit, alpha);
}

} // namespace subtitle::skia::viz
