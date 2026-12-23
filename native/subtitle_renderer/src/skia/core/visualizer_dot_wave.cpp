// Preset "dot_wave": spectra bent around one circle (fine bars pointing in, a white line and
// dots pointing out, loose dots inside), white waveform lines running off to both edges, and
// small white cubes tumbling outwards over a four-colour gradient. The dot ring drops the
// lines, shortens the bars and swaps the cubes for thin plates. The swirl twists two spectrum
// lines around the circle until their peaks trail off as long arcs, points the bars outwards
// and sends tetrahedra flying.
#include "visualizer_kit.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkMaskFilter.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkImageFilters.h"
#include "include/effects/SkRuntimeEffect.h"

#include <algorithm>
#include <stdexcept>

namespace subtitle::skia::viz {
namespace {

struct Palette {
    SkColor4f bars, barCore, innerDots, outerDots;
    SkColor4f sky[4]; // top right of the bottom edge, top, left, bottom right
    SkColor4f ticks = bars, swirl = bars;
};

Palette palette(const AudioVisualizer& visualizer, bool dotRing, bool swirl) {
    if (visualizer.scheme == VisualizerScheme::Custom) {
        const auto& [main, accent, ground] = visualizer.custom;
        const SkColor4f white{1, 1, 1, 1}, black{0, 0, 0, 1};
        return {main, mix(main, white, .3f), mix(accent, white, .45f), accent,
                {ground, mix(ground, accent, .12f), mix(ground, black, .7f), mix(ground, black, .97f)},
                main, mix(accent, black, .3f)};
    }
    Palette colors{{1, 0, .46f, 1},
                   {1, .27f, 1, 1},
                   {1, .56f, .76f, 1},
                   {.93f, .32f, .62f, 1},
                   {{.615f, .056f, .55f, 1},
                    dotRing ? SkColor4f{.965f, 0, .328f, 1} : SkColor4f{.732f, 0, .292f, 1},
                    {.133f, .03f, .19f, 1},
                    {.005f, .003f, .006f, 1}}};
    if (swirl) {
        colors.bars = {1, 0, .55f, 1};
        colors.ticks = {1, 0, .6f, 1};
        colors.swirl = {.6f, .05f, .39f, 1};
        colors.sky[0] = {.63f, 0, .57f, 1};
        colors.sky[1] = {1, 0, .345f, 1};
        colors.sky[2] = {.14f, .055f, .16f, 1};
        colors.sky[3] = {0, .27f, .82f, 1};
    }
    float turn = 0.f, pale = 0.f;
    switch (visualizer.scheme) {
    case VisualizerScheme::Default:
    case VisualizerScheme::Custom: return colors;
    case VisualizerScheme::Gold: turn = 72.f; break;
    case VisualizerScheme::Emerald: turn = -168.f; break;
    case VisualizerScheme::Ruby: turn = 26.f; break;
    case VisualizerScheme::Violet: turn = -58.f; break;
    case VisualizerScheme::Rose: turn = 6.f, pale = .3f; break;
    }
    const auto shift = [&](SkColor4f& color) { color = mix(turnHue(color, turn), SkColor4f{1, 1, 1, 1}, pale); };
    for (SkColor4f* color : {&colors.bars, &colors.barCore, &colors.innerDots, &colors.outerDots, &colors.ticks,
                             &colors.swirl}) shift(*color);
    for (SkColor4f& color : colors.sky) color = turnHue(color, turn);
    if (pale > 0.f)
        for (int i = 0; i < 2; ++i) colors.sky[i] = mix(colors.sky[i], SkColor4f{1, .8f, .9f, 1}, .35f);
    return colors;
}

void drawBackground(SkCanvas& canvas, const Palette& colors, float width, float height, float alpha, bool swirl) {
    const float sx = width / 1920.f, sy = height / 1080.f;
    drawFourColors(canvas,
                   {{{812 * sx, 1896 * sy}, colors.sky[0]},
                    {{508 * sx, -197 * sy}, colors.sky[1]},
                    {{-96 * sx, 1332 * sy}, colors.sky[2]},
                    {{(swirl ? 664 : 1104) * sx, 1548 * sy}, colors.sky[3]}},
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

// Every corner joined to every other: the outline of the four, lit unevenly where faces overlap.
void drawTetrahedron(SkCanvas& canvas, SkPoint at, float size, float yaw, float pitch, float roll, SkColor4f color,
                     float blur) {
    constexpr float kCorners[4][3] = {{1, 1, 1}, {1, -1, -1}, {-1, 1, -1}, {-1, -1, 1}};
    const float cy = std::cos(yaw), sy = std::sin(yaw), cp = std::cos(pitch), sp = std::sin(pitch);
    const float cr = std::cos(roll), sr = std::sin(roll);
    float p[4][3];
    for (int i = 0; i < 4; ++i) {
        const float x = cy * kCorners[i][0] + sy * kCorners[i][2], z = cy * kCorners[i][2] - sy * kCorners[i][0];
        const float y = cp * kCorners[i][1] - sp * z;
        p[i][0] = cr * x - sr * y, p[i][1] = sr * x + cr * y, p[i][2] = sp * kCorners[i][1] + cp * z;
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    if (blur > .5f) paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, blur));
    for (int skipped = 0; skipped < 4; ++skipped) {
        const float* a = p[(skipped + 1) % 4];
        const float* b = p[(skipped + 2) % 4];
        const float* c = p[(skipped + 3) % 4];
        // Only the faces turned to the camera: those whose missing corner lies behind them.
        const float nx = (b[1] - a[1]) * (c[2] - a[2]) - (b[2] - a[2]) * (c[1] - a[1]);
        const float ny = (b[2] - a[2]) * (c[0] - a[0]) - (b[0] - a[0]) * (c[2] - a[2]);
        const float nz = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
        const float* d = p[skipped];
        const float behind = nx * (d[0] - a[0]) + ny * (d[1] - a[1]) + nz * (d[2] - a[2]);
        const float facing = (behind < 0.f ? nz : -nz) / std::max(std::sqrt(nx * nx + ny * ny + nz * nz), 1e-4f);
        if (facing <= 0.f) continue;
        SkPathBuilder face;
        const auto corner = [&](const float* v) { return SkPoint{at.x() + size * v[0], at.y() + size * v[1]}; };
        face.moveTo(corner(a)).lineTo(corner(b)).lineTo(corner(c)).close();
        paint.setColor4f(withAlpha(color, color.fA * (.72f + .28f * facing)));
        canvas.drawPath(face.detach(), paint);
    }
}

// Cubes (or thin plates, or tetrahedra) born small all over the space and growing as they fly towards the
// camera; the ones near the edge of the frame are out of focus.
void drawDebris(SkCanvas& canvas, const VisualizerFrame& frame, int tMs, SkPoint center, float width, float height,
                float unit, float alpha, bool plates, bool swirl) {
    const double clock = motionClock(tMs, frame, .35f);
    forEachParticle(plates || swirl ? 58 : 42, clock, .95f, .2f, 0xc0beu, [&](const Particle& particle) {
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
        if (swirl) {
            drawTetrahedron(canvas, at, std::min(side * .38f, 30.f * unit), h(5) * 6.28f + spin,
                            h(6) * 6.28f + spin * .6f, h(7) * 6.28f,
                            withAlpha(white, std::min(1.f, white.fA * (.85f + .45f * h(8)))), blur);
        } else if (plates) {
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

// A picture twisted about `center`: by `degrees` in the middle, evenly less further out, not at
// all from `reach` on.
struct Twirl {
    SkPoint center;
    float degrees, reach;
};

sk_sp<SkImageFilter> twirled(const Twirl& twirl, sk_sp<SkImageFilter> input) {
    // Neighbouring rings slide past each other by several pixels, hence the samples in between.
    static const auto program = SkRuntimeEffect::MakeForShader(SkString(R"(
        uniform shader u_content;
        uniform float2 u_center;
        uniform float u_turn;
        uniform float u_reach;
        half4 main(float2 p) {
            float2 v = p - u_center;
            float r = length(v);
            if (r < 1.0 || r >= u_reach) return u_content.eval(p);
            v /= r;
            half4 sum = half4(0.0);
            for (int i = 0; i < 4; ++i) {
                float at = r + (float(i) - 1.5) * 0.25;
                float a = u_turn * (1.0 - at / u_reach);
                float c = cos(a), s = sin(a);
                sum += u_content.eval(u_center + at * float2(v.x * c + v.y * s, v.y * c - v.x * s));
            }
            return sum * 0.25;
        })"));
    if (!program.effect) throw std::runtime_error("Skia 旋转扭曲着色器编译失败");
    SkRuntimeShaderBuilder shader(program.effect);
    shader.uniform("u_center") = SkV2{twirl.center.x(), twirl.center.y()};
    shader.uniform("u_turn") = twirl.degrees * kPi / 180.f;
    shader.uniform("u_reach") = twirl.reach;
    return SkImageFilters::RuntimeShader(shader, 2.f * twirl.reach, "u_content", std::move(input));
}

// Halos gain on the way out, which lifts a weak channel towards the strong ones: start lower.
// Brightness goes into alpha, or a dim colour would darken a light background.
SkColor4f deep(SkColor4f color) {
    const float top = std::max({color.fR, color.fG, color.fB, 1e-3f});
    const auto lower = [top](float v) { return (v / top) * (v / top); };
    return {lower(color.fR), lower(color.fG), lower(color.fB), top};
}

// A glowing line, twisted together with its glow: the peaks trail off as long soft ribbons.
void strokeTwirled(SkCanvas& canvas, const SkPath& path, SkColor4f color, float width, const Twirl& twirl, float unit,
                   float alpha) {
    // Twisting keeps every distance from the centre, so the furthest point bounds the result.
    float reach = 0.f;
    for (const SkPoint point : path.points()) reach = std::max(reach, SkPoint::Distance(point, twirl.center));
    reach += 22.f * unit;
    const SkRect area = SkRect::MakeLTRB(twirl.center.x() - reach, twirl.center.y() - reach, twirl.center.x() + reach,
                                         twirl.center.y() + reach);
    const auto glow = [&](float sigma, float gain) {
        const float m[20] = {gain, 0, 0, 0, 0, 0, gain, 0, 0, 0, 0, 0, gain, 0, 0, 0, 0, 0, gain, 0};
        return SkImageFilters::ColorFilter(SkColorFilters::Matrix(m),
                                           SkImageFilters::Blur(sigma * unit, sigma * unit, nullptr));
    };
    auto lit = SkImageFilters::Blend(SkBlendMode::kPlus, glow(.7f, .75f), glow(2.6f, 1.1f));
    lit = SkImageFilters::Blend(SkBlendMode::kPlus, std::move(lit), glow(7.f, 2.4f));
    SkPaint layer;
    layer.setBlendMode(SkBlendMode::kPlus);
    layer.setAlphaf(alpha);
    layer.setImageFilter(twirled(twirl, SkImageFilters::Crop(area, std::move(lit))));
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.clipRect(area);
    canvas.saveLayer(area, &layer);
    stroke(canvas, path, color, width, color.fA);
}

void drawSwirl(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint center, float unit,
               float intensity, float alpha) {
    using Style = SpectrumRing::Style;
    const auto reach = [&](float nominal) { return nominal * .1145f * unit * intensity; };
    const auto at = [&](float x, float y) { return SkPoint{center.x() + x * unit, center.y() + y * unit}; };
    const float radius = 267.f * unit;
    const SkPath ticks = spectrumRing(
        frame, {6101, 7001, 101, radius * 1.47f, reach(2701 * 1.47f), Style::Bars, false, true}, at(4.4f, 0.f));
    const SkPath dots = spectrumRing(
        frame, {100, 1000, 121, radius * 1.57f, reach(2800 * 1.57f), Style::Dots, false, true}, at(4.7f, 0.f));
    const SkPath bars = spectrumRing(frame, {100, 1000, 121, radius, reach(2100), Style::Bars}, at(-3.f, 2.f));
    const SkPath white = spectrumRing(frame, {100, 1000, 121, radius, reach(1430), Style::Line}, at(-3.f, 10.f));
    const SkPath inner = spectrumRing(
        frame, {100, 1000, 121, radius * .79f, reach(2100 * .79f), Style::Line}, at(2.4f, 0.f));
    const SkColor4f pearl = mix(colors.swirl, SkColor4f{.78f, .7f, 1, 1}, .88f);
    const SkColor4f core = mix(colors.bars, SkColor4f{1, .62f, 1, 1}, .95f);
    {
        BloomLayer bloom(canvas, {{3.f * unit, 1.2f}, {10.f * unit, 2.8f}});
        stroke(canvas, ticks, deep(colors.ticks), 2.f * unit, alpha * .7f);
        stroke(canvas, bars, deep(colors.bars), 2.2f * unit, alpha);
        bloom.finish();
    }
    strokeTwirled(canvas, inner, deep(colors.swirl), 1.5f * unit, {at(0.f, 0.f), 1116.f, 516.f * unit}, unit, alpha);
    strokeTwirled(canvas, white, pearl, 2.f * unit, {at(-6.f, 1.f), 432.f, 576.f * unit}, unit, alpha);
    stroke(canvas, ticks, core, 2.6f * unit, alpha * .8f);
    stroke(canvas, dots, mix(core, colors.bars, .25f), 3.4f * unit, alpha * .5f);
    stroke(canvas, bars, core, 1.9f * unit, alpha * .9f);
}
} // namespace

void drawDotWave(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                 float width, float height, float alpha) {
    if (visualizer.variant == VisualizerVariant::Pulse) {
        drawDotPulse(canvas, visualizer, frame, tMs, width, height, alpha);
        return;
    }
    using Style = SpectrumRing::Style;
    const bool dotRing = visualizer.variant == VisualizerVariant::DotRing;
    const bool swirl = visualizer.variant == VisualizerVariant::Swirl;
    const auto colors = palette(visualizer, dotRing, swirl);
    const float unit = std::min(width, height) / 1080.f;
    const SkPoint center{width * .5f, height * .5f};
    const SkColor4f white{1, 1, 1, 1};
    if (visualizer.background) drawBackground(canvas, colors, width, height, alpha, swirl);

    const Stage stage = stageFor(visualizer, center, width, height);
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stage.matrix);
    const float radius = 267.f * unit;
    // Pixels at level 1 for a layer of the given nominal height.
    const auto reach = [&](float nominal) { return nominal * .1145f * unit * visualizer.intensity; };
    const float coverRadius = swirl ? 200.f * unit : radius - 4.f * unit;
    if (visualizer.cover) drawCover(canvas, *visualizer.cover, center, coverRadius, alpha);
    if (visualizer.decor) drawDebris(canvas, frame, tMs, center, width, height, unit, alpha, dotRing, swirl);
    const auto finish = [&] {
        if (visualizer.progress)
            drawProgressArc(canvas, progressAt(visualizer, tMs), center, radius * .6f, white, colors.barCore, unit,
                            alpha);
        placed.restore();
        if (visualizer.background) drawVignette(canvas, center, width, height, alpha);
    };
    if (swirl) {
        drawSwirl(canvas, colors, frame, center, unit, visualizer.intensity, alpha);
        finish();
        return;
    }

    if (!dotRing) {
        // The lines run out of the picture on both sides, wherever the ring stands.
        const float left = std::min(stage.visible.left(), 0.f) - 36.f * unit;
        const float right = std::max(stage.visible.right(), width) + 12.f * unit, y = center.y() - 4.f * unit;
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

    finish();
}

} // namespace subtitle::skia::viz
