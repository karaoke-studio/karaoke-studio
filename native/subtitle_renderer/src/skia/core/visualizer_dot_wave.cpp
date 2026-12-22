// Preset "dot_wave": spectra bent around one circle (fine bars pointing in, a white line and
// dots pointing out, loose dots inside), white waveform lines running off to both edges, and
// small white cubes tumbling outwards over a four-colour gradient. The dot ring drops the
// lines, shortens the bars and swaps the cubes for thin plates.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

struct Palette {
    SkColor4f bars, barCore, innerDots, outerDots;
    SkColor4f sky[4]; // top right of the bottom edge, top, left, bottom right
};

Palette palette(VisualizerScheme scheme, bool dotRing) {
    Palette colors{{1, 0, .46f, 1},
                   {1, .27f, 1, 1},
                   {1, .56f, .76f, 1},
                   {.93f, .32f, .62f, 1},
                   {{.615f, .056f, .55f, 1},
                    dotRing ? SkColor4f{.965f, 0, .328f, 1} : SkColor4f{.732f, 0, .292f, 1},
                    {.133f, .03f, .19f, 1},
                    {.005f, .003f, .006f, 1}}};
    float turn = 0.f, pale = 0.f;
    switch (scheme) {
    case VisualizerScheme::Default: return colors;
    case VisualizerScheme::Gold: turn = 72.f; break;
    case VisualizerScheme::Emerald: turn = -168.f; break;
    case VisualizerScheme::Ruby: turn = 26.f; break;
    case VisualizerScheme::Violet: turn = -58.f; break;
    case VisualizerScheme::Rose: turn = 6.f, pale = .3f; break;
    }
    const auto shift = [&](SkColor4f& color) { color = mix(turnHue(color, turn), SkColor4f{1, 1, 1, 1}, pale); };
    for (SkColor4f* color : {&colors.bars, &colors.barCore, &colors.innerDots, &colors.outerDots}) shift(*color);
    for (SkColor4f& color : colors.sky) color = turnHue(color, turn);
    if (pale > 0.f)
        for (int i = 0; i < 2; ++i) colors.sky[i] = mix(colors.sky[i], SkColor4f{1, .8f, .9f, 1}, .35f);
    return colors;
}

void drawBackground(SkCanvas& canvas, const Palette& colors, float width, float height, float alpha) {
    const float sx = width / 1920.f, sy = height / 1080.f;
    drawFourColors(canvas,
                   {{{812 * sx, 1896 * sy}, colors.sky[0]},
                    {{508 * sx, -197 * sy}, colors.sky[1]},
                    {{-96 * sx, 1332 * sy}, colors.sky[2]},
                    {{1104 * sx, 1548 * sy}, colors.sky[3]}},
                   width, height, alpha, .91f);
}

// Darkened corners, over everything else in the picture.
void drawVignette(SkCanvas& canvas, SkPoint center, float width, float height, float alpha) {
    SkMatrix oval = SkMatrix::Translate(center.x(), center.y());
    oval.preScale(1.f, height / width);
    SkPaint paint;
    const auto dark = [alpha](float amount) { return SkColor4f{0, 0, 0, amount * alpha}; };
    paint.setShader(radial({0, 0}, width * .707f,
                           {dark(0), dark(0), dark(.04f), dark(.12f), dark(.26f), dark(.46f), dark(.67f), dark(.82f)},
                           {0.f, .5f, .636f, .707f, .778f, .849f, .919f, 1.f}, &oval));
    canvas.drawPaint(paint);
}

// Cubes (or thin plates) born small all over the space and growing as they fly towards the
// camera; the ones near the edge of the frame are out of focus.
void drawDebris(SkCanvas& canvas, const VisualizerFrame& frame, int tMs, SkPoint center, float width, float height,
                float unit, float alpha, bool plates) {
    const double clock = motionClock(tMs, frame, .35f);
    forEachParticle(plates ? 58 : 42, clock, .95f, .2f, 0xc0beu, [&](const Particle& particle) {
        const auto h = [&](std::uint32_t salt) { return hash01(particle.seed, salt); };
        const float age = particle.age;
        const float depth = 2.f + (h(1) * 2.f - 1.f) * 1.115f - .45f * age; // distance to the camera
        const float x = (h(2) * 2.f - 1.f) * .7f, y = (h(3) * 2.f - 1.f) * .5f;
        const float away = 1.f + .35f * age;
        const float scale = 2.f / std::max(depth, .75f);
        const SkPoint at{center.x() + x * away * scale * width * .62f,
                         center.y() + (y * away - .04f * age) * scale * width * .62f};
        const float side = (4.f + 34.f * age) * (.5f + h(4)) * scale * unit;
        if (at.x() < -side || at.y() < -side || at.x() > width + side || at.y() > height + side) return;
        const float edge = std::hypot((at.x() - center.x()) / (width * .5f), (at.y() - center.y()) / (height * .5f));
        const float blur = std::clamp((edge - .85f) * 9.f, 0.f, 3.f) * unit;
        const float fade = std::min({1.f, age * 8.f, (1.f - age) * 5.f});
        const float spin = float(kPi) * age;
        const SkColor4f white{1, 1, 1, alpha * .74f * fade};
        if (plates) {
            // Mostly seen edge-on, lying roughly level.
            const float tilt = kPi * .5f + (h(5) - .5f) * .34f + spin * .14f * (h(6) - .5f);
            drawCube(canvas, at, side * (1.1f + 1.9f * h(7)), (h(8) - .5f) * .8f, tilt,
                     (h(9) - .5f) * .7f, white, blur, true);
        } else {
            drawCube(canvas, at, side, h(5) * 6.28f + spin, h(6) * 6.28f + spin * .6f, h(7) * 6.28f, white, blur);
        }
    });
}

void stroke(SkCanvas& canvas, const SkPath& path, SkColor4f color, float width, float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeJoin(SkPaint::kMiter_Join);
    paint.setStrokeMiter(3.f);
    paint.setStrokeWidth(width);
    paint.setColor4f(withAlpha(color, alpha));
    canvas.drawPath(path, paint);
}
} // namespace

void drawDotWave(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                 float width, float height, float alpha) {
    using Style = SpectrumRing::Style;
    const bool dotRing = visualizer.variant == VisualizerVariant::DotRing;
    const auto colors = palette(visualizer.scheme, dotRing);
    const float unit = std::min(width, height) / 1080.f;
    const SkPoint center{width * .5f, height * .5f};
    const SkColor4f white{1, 1, 1, 1};
    if (visualizer.background) drawBackground(canvas, colors, width, height, alpha);

    const float radius = 267.f * unit;
    // Pixels at level 1 for a layer of the given nominal height.
    const auto reach = [&](float nominal) { return nominal * .1145f * unit * visualizer.intensity; };
    if (visualizer.cover) drawCover(canvas, *visualizer.cover, center, radius - 4.f * unit, alpha);
    drawDebris(canvas, frame, tMs, center, width, height, unit, alpha, dotRing);

    if (!dotRing) {
        const float left = -36.f * unit, right = width + 12.f * unit, y = center.y() - 4.f * unit;
        const float reachLeft = center.x() - 260.f * unit, reachRight = center.x() + 272.f * unit;
        for (const Style style : {Style::Line, Style::Bars}) {
            SpectrumRing low{20, 2000, 74, 0, reach(1400), style, true, true};
            SpectrumRing high{3101, 6601, 74, 0, reach(1400), style, true, true};
            stroke(canvas, spectrumLine(frame, low, left, reachLeft, y), white, 3.f * unit, alpha * .92f);
            stroke(canvas, spectrumLine(frame, high, reachRight, right, y), white, 3.f * unit, alpha * .92f);
        }
    }

    const SkPath line = spectrumRing(frame, {100, 1000, 121, radius, reach(1430), Style::Line}, center);
    const SkPath bars = spectrumRing(
        frame, {1901, 801, 339, dotRing ? radius * .97f : radius, reach(dotRing ? 711 : 2050), Style::Bars, false, true},
        center);
    const SkPath inner = spectrumRing(
        frame, {100, 1000, 121, dotRing ? radius * .93f : radius, reach(2800), Style::Dots, false, true}, center);
    const SkPath outer = spectrumRing(frame, {100, 1000, 121, radius, reach(2100), Style::Dots}, center);
    const SkPath far = spectrumRing(frame, {100, 1000, 121, radius * 1.13f, reach(2100 * 1.13f), Style::Dots}, center);
    {
        BloomLayer bloom(canvas, {{3.f * unit, 1.f}, {8.5f * unit, 2.1f}});
        stroke(canvas, bars, colors.bars, 1.9f * unit, alpha);
        stroke(canvas, inner, colors.bars, 3.4f * unit, alpha);
        stroke(canvas, line, white, 1.7f * unit, alpha);
        bloom.finish();
    }
    stroke(canvas, bars, colors.barCore, 1.6f * unit, alpha * .85f);
    stroke(canvas, far, colors.outerDots, 2.f * unit, alpha * .9f);
    stroke(canvas, outer, colors.outerDots, 2.f * unit, alpha * .9f);
    stroke(canvas, inner, colors.innerDots, 4.4f * unit, alpha);
    stroke(canvas, inner, colors.bars, 1.3f * unit, alpha * .5f);
    stroke(canvas, line, white, 1.7f * unit, alpha);

    if (visualizer.progress)
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, radius * .6f, white, colors.barCore, unit, alpha);
    if (visualizer.background) drawVignette(canvas, center, width, height, alpha);
}

} // namespace subtitle::skia::viz
