// Preset "neon_ring" (modelled on template 2, "Audio Spectrum Music Visualizer"):
// a white-hot spectrum ring (or line) under a stack of glows, glass splinters
// bursting out of it towards the camera, radial light streaks, a light source
// below the frame and drifting bokeh.
#include "visualizer_kit.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkMaskFilter.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkRRect.h"

#include <algorithm>
#include <array>

namespace subtitle::skia::viz {
namespace {

struct Palette {
    SkColor4f core, glow, fill, bgInner, bgOuter;
};

Palette palette(VisualizerScheme scheme) {
    switch (scheme) {
    case VisualizerScheme::Default: return {rgb(0xc8f6ff), rgb(0x2ab8ff), rgb(0x2a6cff), rgb(0x30365a), rgb(0x0a0b18)};
    case VisualizerScheme::Gold: return {rgb(0xfff0c0), rgb(0xffaa22), rgb(0xff7000), rgb(0x4a3020), rgb(0x0e0805)};
    case VisualizerScheme::Emerald: return {rgb(0xd0fff0), rgb(0x22e6a8), rgb(0x00b57c), rgb(0x24433e), rgb(0x060d0c)};
    case VisualizerScheme::Ruby: return {rgb(0xffa858), rgb(0xff4a78), rgb(0xe8285a), rgb(0x3a1a32), rgb(0x0e070f)};
    case VisualizerScheme::Violet: return {rgb(0xeee0ff), rgb(0xa060ff), rgb(0x6a2cff), rgb(0x382c5c), rgb(0x0b0918)};
    case VisualizerScheme::Rose: return {rgb(0xffe0f2), rgb(0xff55bc), rgb(0xe8208e), rgb(0x4c2846), rgb(0x0f0710)};
    }
    return palette(VisualizerScheme::Default);
}

// `base` paints the dark gradient, only when the preset supplies the background; the light
// on top of it (haze, the source below, triangles and bokeh) is added over any background.
void drawBackground(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
                    float width, float height, float unit, float alpha, bool base) {
    SkPaint paint;
    if (base) {
        paint.setShader(linear({0, 0}, {0, height},
                               {withAlpha(colors.bgOuter, alpha),
                                withAlpha(mix(colors.bgOuter, colors.bgInner, .3f), alpha),
                                withAlpha(mix(colors.bgOuter, colors.bgInner, .8f), alpha)},
                               {0.f, .5f, 1.f}));
        canvas.drawPaint(paint);
    }
    paint.setBlendMode(SkBlendMode::kPlus);
    // Haze around the ring.
    paint.setShader(radial(center, height * .95f,
                           {withAlpha(mix(colors.bgInner, colors.glow, .25f), alpha * (.32f + .2f * frame.low)),
                            withAlpha(colors.bgInner, alpha * .16f), withAlpha(colors.bgInner, 0.f)},
                           {0.f, .45f, 1.f}));
    canvas.drawPaint(paint);
    // The light source just below the frame, flaring sideways.
    const SkPoint source{center.x(), height * 1.04f};
    const float glow = alpha * (.55f + .45f * frame.low + .25f * frame.pulse);
    SkMatrix wide = SkMatrix::Scale(2.6f, 1.f);
    wide.postTranslate(-source.x() * 1.6f, 0);
    paint.setShader(radial(source, height * .42f,
                           {withAlpha(mix(colors.glow, SkColor4f{1, 1, 1, 1}, .25f), glow * .55f),
                            withAlpha(colors.fill, glow * .16f), withAlpha(colors.fill, 0.f)},
                           {0.f, .35f, 1.f}, &wide));
    canvas.drawPaint(paint);
    paint.setShader(radial(source, height * .16f,
                           {withAlpha(SkColor4f{1, 1, 1, 1}, glow * .7f), withAlpha(colors.glow, glow * .2f),
                            withAlpha(colors.glow, 0.f)},
                           {0.f, .4f, 1.f}));
    canvas.drawPaint(paint);
    paint.setShader(nullptr);
    // Faint, huge triangles turning slowly behind everything.
    const double seconds = double(tMs) / 1000.0;
    const float diagonal = std::hypot(width, height);
    for (int block = 0; block < 6; ++block) {
        const auto h = [block](std::uint32_t salt) { return hash01(std::uint32_t(block), 0xb10cu ^ salt); };
        const float orbit = float(seconds) * (.006f + .01f * h(1)) * (h(2) < .5f ? 1.f : -1.f);
        const SkPoint middle = polar(center, diagonal * (.18f + .28f * h(3)), h(4) * 2.f * kPi + orbit);
        const float size = (300.f + 380.f * h(5)) * unit;
        const float spin = h(6) * 2.f * kPi + float(seconds) * (.015f + .025f * h(7)) * (h(8) < .5f ? 1.f : -1.f);
        SkPathBuilder triangle;
        for (int corner = 0; corner < 3; ++corner) {
            const SkPoint p = polar(middle, size * (.55f + .45f * h(12 + corner)),
                                    spin + float(corner) * 2.f * kPi / 3.f + (h(9 + corner) - .5f) * .6f);
            corner == 0 ? triangle.moveTo(p) : triangle.lineTo(p);
        }
        triangle.close();
        paint.setColor4f(withAlpha(colors.glow, alpha * (.006f + .01f * h(15)) * (.7f + .8f * frame.low)));
        canvas.drawPath(triangle.detach(), paint);
    }
    // Large drifting bokeh.
    for (int dot = 0; dot < 9; ++dot) {
        const auto h = [dot](std::uint32_t salt) { return hash01(std::uint32_t(dot), 0xb0e1u ^ salt); };
        const SkPoint at{width * (h(1) + .03f * smoothNoise(seconds * .07, 700u + dot)),
                         height * (h(2) + .04f * smoothNoise(seconds * .05, 760u + dot))};
        drawBokeh(canvas, at, (45.f + 90.f * h(3)) * unit, mix(colors.glow, colors.core, h(4) * .5f),
                  alpha * (.025f + .04f * h(5)) * (.6f + .8f * frame.level));
    }
}

// Volumetric streaks: every spike throws light outward and inward from the centre.
void drawRadialStreaks(SkCanvas& canvas, const Palette& colors, const std::vector<float>& heights, SkPoint center,
                       float radius, float rotation, float unit, float alpha) {
    const int count = int(heights.size());
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 6.f * unit));
    const float reach = radius * 2.6f;
    // Glassy, lavender-tinted light, as in the template.
    const SkColor4f ray = mix(colors.glow, rgb(0x9c8cff), .55f);
    for (int i = 0; i < count; ++i) {
        const float h = heights[std::size_t(i)];
        const float strength = std::clamp(.25f + h / (110.f * unit), 0.f, 1.3f);
        const float angle = rotation + (float(i) + .5f) / float(count) * 2.f * kPi;
        const float spread = (1.f + 1.6f * hash01(std::uint32_t(i), 0x57u)) * kPi / 180.f * (1.f + strength);
        SkPathBuilder wedge;
        wedge.moveTo(polar(center, radius * .15f, angle));
        wedge.lineTo(polar(center, reach, angle - spread));
        wedge.lineTo(polar(center, reach, angle + spread));
        wedge.close();
        paint.setShader(radial(center, reach,
                               {withAlpha(ray, 0.f), withAlpha(ray, alpha * .3f * strength),
                                withAlpha(ray, alpha * .2f * strength), withAlpha(ray, 0.f)},
                               {0.f, .32f, .45f, 1.f}));
        canvas.drawPath(wedge.detach(), paint);
    }
}

// Vertical light columns rising from the line for the linear shapes.
void drawLightColumns(SkCanvas& canvas, const Palette& colors, const std::vector<float>& heights, float left,
                      float right, float baseline, float height, float unit, float alpha) {
    const int count = int(heights.size());
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 10.f * unit));
    for (int i = 0; i < 2 * count; i += 3) {
        const int band = i < count ? count - 1 - i : i - count;
        const float strength = std::clamp(heights[std::size_t(band)] / (180.f * unit), 0.f, 1.2f);
        if (strength < .05f) continue;
        const float x = left + (right - left) * (float(i) + .5f) / float(2 * count);
        const float w = 6.f * unit;
        paint.setShader(linear({x, 0}, {x, height},
                               {withAlpha(colors.glow, 0.f), withAlpha(colors.glow, alpha * .14f * strength),
                                withAlpha(colors.glow, 0.f)},
                               {0.f, baseline / height, 1.f}));
        canvas.drawRect(SkRect::MakeLTRB(x - w, 0, x + w, height), paint);
    }
}

// Splinters burst out of the shape, tumble and fly towards the camera.
template <typename Emit>
void drawSplinters(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float unit,
                   float travel, float alpha, float warm, bool squares, Emit&& emit) {
    const double clock = motionClock(tMs, frame, 2.2f);
    const float energy = std::clamp(.55f + 1.2f * frame.level + .6f * frame.pulse, 0.f, 1.8f);
    forEachParticle(squares ? 150 : 190, clock, 3.4f, .45f, 0x5b1du, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        if (h(13) > .03f + .97f * warm) return; // the burst builds up over the opening seconds
        SkPoint start, direction;
        emit(h, start, direction);
        const float age = p.age;
        const float distance = travel * (.02f + .98f * std::pow(age, 1.7f)) * (.35f + .8f * h(5));
        const float depth = 1.f + 2.2f * age * age * h(6); // grows as it nears the camera
        Shard shard;
        shard.seed = p.seed;
        shard.square = squares;
        shard.triangle = !squares;
        shard.face = squares ? 1.f : .3f;
        shard.center = {start.x() + direction.x() * distance, start.y() + direction.y() * distance};
        shard.size = (squares ? 9.f + 13.f * h(7) : 11.f + 20.f * h(7)) * unit * depth;
        shard.turn = h(8) * 2.f * kPi + age * (h(9) - .5f) * 7.f;
        shard.tilt = h(10) * 2.f * kPi + age * (2.f + 5.f * h(11));
        const float fade = std::min(age / .08f, 1.f) * std::pow(1.f - age, 1.3f);
        shard.alpha = alpha * fade * energy * (.6f + .6f * h(12)) * (squares ? 1.f : 1.35f);
        shard.blur = std::max(depth - 1.6f, 0.f) * 3.5f * unit; // out of focus close to the lens
        drawShard(canvas, shard, squares ? colors.glow : mix(colors.core, rgb(0xffd070), .4f), colors.glow);
    });
}

void drawLatticeRing(SkCanvas& canvas, const VisualizerFrame& frame, SkPoint center, float radius, float rotation,
                     const Palette& colors, float unit, float alpha, float flash, float intensity, int tMs) {
    // AE's Audio Spectrum along a circle, drawn on both sides of the path: every frequency sets an
    // outer and an inner point, joined into two outlines and braced by one zigzag running round the
    // ring. A loud stretch fans out as a hatched crystal across the ring, its edge jagged where the
    // bins alternate; quiet stretches stay a thin chain of triangles. The spectrum runs once round
    // the ring clockwise from ten o'clock, so the lows stand up over the top.
    constexpr int kSamples = 120;
    const std::vector<float> raw = displayHeights(frame.bands, kSamples, 1.f, intensity);
    float mean = 0.f, peak = 0.f;
    for (float v : raw) {
        mean += v;
        peak = std::max(peak, v);
    }
    mean /= float(kSamples);
    const double seconds = double(tMs) / 1000.0;
    std::vector<float> lift(static_cast<std::size_t>(kSamples));
    for (int i = 0; i < kSamples; ++i) {
        const float above = std::max(raw[std::size_t(i)] - 1.05f * mean, 0.f) / std::max(peak - 1.05f * mean, .2f);
        // Neighbouring bins flicker on their own, which roughens a lobe's edge.
        const float flicker = std::max(1.f + .35f * smoothNoise(seconds * 5.0, 1300u + std::uint32_t(i)), 0.f);
        lift[std::size_t(i)] = std::clamp(above * flicker, 0.f, 1.25f);
    }
    std::vector<float> heights(static_cast<std::size_t>(kSamples));
    const auto at = [&](int i) { return lift[std::size_t((i + kSamples) % kSamples)]; };
    for (int i = 0; i < kSamples; ++i) {
        const float u = float(i) / float(kSamples - 1);
        // Lobes several bins wide, with every other bin cut back so the outer edge zigzags.
        const float lobe = .3f * at(i) + .22f * (at(i - 1) + at(i + 1)) + .13f * (at(i - 2) + at(i + 2));
        const float sharp = std::min(lobe * (i % 2 == 0 ? 1.15f : .8f), 1.1f);
        const float tilt = .35f + .9f * std::pow(1.f - u, 1.3f);
        // Every bin keeps a little life of its own, so even the quiet ladder is lumpy.
        const float ripple = 14.f * unit * std::pow(raw[std::size_t(i)], 2.f) * (1.f + .5f * smoothNoise(seconds * 6.0, 1400u + std::uint32_t(i)));
        heights[std::size_t(i)] = ripple + 200.f * unit * tilt * std::pow(sharp, 1.9f);
    }
    const float start = rotation - kPi * 5.f / 6.f;
    const float step = 2.f * kPi / float(kSamples);
    const float band = 7.f * unit;
    std::vector<SkPoint> outer(static_cast<std::size_t>(kSamples)), inner(static_cast<std::size_t>(kSamples));
    for (int i = 0; i < kSamples; ++i) {
        const float a = start + float(i) * step;
        // The path itself wobbles a little, so the ladder never reads as a drawn circle.
        const float r = radius * (1.f + .035f * smoothNoise(seconds * .6 + double(i) * .08, 1500u));
        const float h = heights[std::size_t(i)];
        outer[std::size_t(i)] = polar(center, r + band + h, a);
        // Crystals grow inwards too, so a loud bin reads as a diamond across the ring.
        inner[std::size_t(i)] = polar(center, std::max(r - band - .7f * h, r * .45f), a);
    }
    SkPathBuilder outline, rungs, truss;
    for (int i = 0; i < kSamples; ++i) {
        i == 0 ? outline.moveTo(outer[0]) : outline.lineTo(outer[std::size_t(i)]);
    }
    outline.close();
    for (int i = 0; i < kSamples; ++i) {
        i == 0 ? outline.moveTo(inner[0]) : outline.lineTo(inner[std::size_t(i)]);
    }
    outline.close();
    // The ring is a truss: one zigzag runs round it, so quiet stretches read as a chain of triangles.
    for (int i = 0; i <= kSamples; ++i) {
        const std::size_t k = std::size_t(i % kSamples);
        const SkPoint point = (i % 2 == 0) ? inner[k] : outer[k];
        i == 0 ? truss.moveTo(point) : truss.lineTo(point);
    }
    // Crystals are hatched across as well.
    for (int i = 0; i < kSamples; ++i) {
        if (heights[std::size_t(i)] < 16.f * unit) continue;
        rungs.moveTo(inner[std::size_t(i)]);
        rungs.lineTo(outer[std::size_t(i)]);
    }
    outline.setFillType(SkPathFillType::kEvenOdd);
    const SkPath outlinePath = outline.detach();
    SkPaint fill;
    fill.setAntiAlias(true);
    fill.setBlendMode(SkBlendMode::kPlus);
    fill.setColor4f(withAlpha(colors.fill, alpha * (.06f + .05f * flash)));
    canvas.drawPath(outlinePath, fill);
    const SkColor4f edge = mix(colors.core, rgb(0xffe6a0), .6f);
    const SkPath trussPath = truss.detach();
    // A soft coral halo hugs the outline, the way the reference's glow does: a few wide, faint
    // strokes stacked, which costs far less than blurring the ring on the CPU.
    const SkColor4f halo = mix(colors.fill, colors.core, .3f);
    const float haloAlpha = alpha * (1.f + .35f * flash);
    strokeHot(canvas, outlinePath, halo, 22.f * unit, haloAlpha * .035f, 0.f);
    strokeHot(canvas, outlinePath, halo, 12.f * unit, haloAlpha * .05f, 0.f);
    strokeHot(canvas, outlinePath, halo, 6.f * unit, haloAlpha * .08f, 0.f);
    strokeHot(canvas, rungs.detach(), edge, 1.2f * unit, alpha * .75f, .15f);
    strokeHot(canvas, trussPath, edge, 1.3f * unit, alpha * .85f, .2f);
    strokeHot(canvas, outlinePath, edge, 1.7f * unit, alpha, .3f);
}

// Panes of lavender glass thrown out of the ring, smeared by their own speed.
void drawGlassPanes(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
                    float radius, float reach, float unit, float alpha, float warm) {
    const double clock = motionClock(tMs, frame, 1.4f);
    const SkColor4f glass = mix(rgb(0xb2a4ff), colors.glow, .18f);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    forEachParticle(36, clock, 3.f, .4f, 0x91a5u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        if (h(11) > warm) return;
        const float angle = h(1) * 2.f * kPi;
        const float distance = radius * (.75f + .4f * h(2)) + reach * std::pow(p.age, 1.5f) * (.4f + .6f * h(3));
        const SkPoint middle = polar(center, distance, angle);
        const SkPoint along{std::cos(angle), std::sin(angle)};
        const SkPoint across{-along.y(), along.x()};
        const float length = (80.f + 170.f * h(4)) * unit * (.7f + .6f * p.age);
        const float wide = (22.f + 50.f * h(5)) * unit;
        const auto corner = [&](float a, float b) {
            return SkPoint{middle.x() + along.x() * a * length + across.x() * b * wide,
                           middle.y() + along.y() * a * length + across.y() * b * wide};
        };
        SkPathBuilder pane;
        pane.moveTo(corner(-.5f, -.5f + .4f * h(6)));
        pane.lineTo(corner(.5f - .3f * h(7), -.5f));
        pane.lineTo(corner(.5f, .3f + .2f * h(8)));
        pane.lineTo(corner(-.4f + .3f * h(9), .5f));
        pane.close();
        const SkPath path = pane.detach();
        const float fade = std::min(p.age / .15f, 1.f) * std::pow(1.f - p.age, 1.2f);
        const float strength = alpha * fade * (.6f + .5f * frame.level) * (.5f + .5f * h(10));
        paint.setStyle(SkPaint::kFill_Style);
        paint.setColor4f(withAlpha(glass, strength * .5f));
        canvas.drawPath(path, paint);
        paint.setStyle(SkPaint::kStroke_Style);
        paint.setStrokeWidth(1.4f * unit);
        paint.setColor4f(withAlpha(mix(glass, SkColor4f{1, 1, 1, 1}, .3f), strength * .3f));
        canvas.drawPath(path, paint);
    });
}

void drawCircularBands(SkCanvas& canvas, const std::vector<float>& half, SkPoint center, float radius, float rotation,
                       const Palette& colors, float unit, float alpha, float flash) {
    const int n = int(half.size());
    const int count = 2 * n;
    const float step = 2.f * kPi / float(count);
    const float barWidth = radius * step * .82f;
    SkPathBuilder boxes, cores;
    for (int i = 0; i < count; ++i) {
        const int band = i < n ? i : count - 1 - i;
        const float h = std::max(half[std::size_t(band)], 3.f * unit);
        const float angle = rotation - kPi * .5f + (float(i) + .5f) * step;
        SkMatrix m = SkMatrix::Translate(center.x(), center.y());
        m.preRotate(angle * 180.f / kPi + 90.f);
        // In the rotated frame the bar grows upwards (negative y) from the ring.
        const SkRect outer = SkRect::MakeLTRB(-barWidth * .5f, -(radius + h), barWidth * .5f, -radius);
        const SkRect inside = SkRect::MakeLTRB(-barWidth * .5f, -radius, barWidth * .5f, -(radius - h * .3f));
        const auto quad = [&](SkPathBuilder& into, const SkRect& r) {
            into.moveTo(m.mapPoint({r.left(), r.top()}));
            into.lineTo(m.mapPoint({r.right(), r.top()}));
            into.lineTo(m.mapPoint({r.right(), r.bottom()}));
            into.lineTo(m.mapPoint({r.left(), r.bottom()}));
            into.close();
        };
        quad(boxes, outer);
        quad(cores, inside);
    }
    const SkPath boxPath = boxes.detach();
    SkPaint fill;
    fill.setAntiAlias(true);
    fill.setBlendMode(SkBlendMode::kPlus);
    fill.setColor4f(withAlpha(colors.fill, alpha * (.16f + .1f * flash)));
    canvas.drawPath(boxPath, fill);
    const SkColor4f line = mix(colors.glow, colors.core, .2f);
    strokeHot(canvas, boxPath, line, 2.4f * unit, alpha, .8f);
    strokeHot(canvas, cores.detach(), line, 1.8f * unit, alpha * .7f, .6f);
    SkPathBuilder base;
    base.addCircle(center.x(), center.y(), radius);
    strokeHot(canvas, base.detach(), colors.core, 2.6f * unit, alpha * (.75f + .25f * flash), .9f);
}

float linearX(int index, int total, float left, float right) {
    return left + (right - left) * (float(index) + .5f) / float(total);
}

void drawLinearSpikes(SkCanvas& canvas, const std::vector<float>& half, float width, float baseline,
                      const Palette& colors, float unit, float alpha, float flash) {
    // Lens-shaped swells along the line, filled with vertical hatching.
    const int n = int(half.size());
    const float left = width * .03f, right = width * .97f;
    const int total = 2 * n;
    std::vector<float> h(static_cast<std::size_t>(total));
    for (int i = 0; i < total; ++i) h[std::size_t(i)] = half[std::size_t(i < n ? n - 1 - i : i - n)];
    const auto envelope = [&](float x) {
        const float f = std::clamp((x - left) / (right - left) * float(total) - .5f, 0.f, float(total - 1));
        const int i = int(f);
        const float t = f - float(i);
        const float a = h[std::size_t(i)], b = h[std::size_t(std::min(i + 1, total - 1))];
        // Each band swells to a point in its own cell, so neighbouring cells read as separate lenses.
        const float swell = std::pow(std::sin(t * kPi), .7f);
        return (a * (1.f - t) + b * t) * (.35f + .65f * swell);
    };
    SkPathBuilder top, bottom, hatch;
    top.moveTo(0, baseline);
    bottom.moveTo(0, baseline);
    const float stepX = 2.f * unit;
    for (float x = left; x <= right; x += stepX) {
        const float e = envelope(x);
        top.lineTo(x, baseline - e);
        bottom.lineTo(x, baseline + e * .9f);
    }
    top.lineTo(width, baseline);
    bottom.lineTo(width, baseline);
    const float hatchStep = std::max((right - left) / float(total) / 3.f, 3.f * unit);
    for (float x = left + hatchStep * .5f; x < right; x += hatchStep) {
        const float e = envelope(x);
        if (e < 4.f * unit) continue;
        hatch.moveTo(x, baseline - e);
        hatch.lineTo(x, baseline + e * .9f);
    }
    const SkColor4f line = mix(colors.glow, colors.core, .25f);
    strokeHot(canvas, hatch.detach(), colors.glow, 1.4f * unit, alpha * .55f, .5f);
    strokeHot(canvas, top.detach(), line, 2.8f * unit, alpha, .85f);
    strokeHot(canvas, bottom.detach(), line, 2.8f * unit, alpha, .85f);
    SkPathBuilder axis;
    axis.moveTo(0, baseline);
    axis.lineTo(width, baseline);
    strokeHot(canvas, axis.detach(), colors.core, 2.2f * unit, alpha * (.8f + .2f * flash), .95f);
}

void drawLinearBands(SkCanvas& canvas, const std::vector<float>& half, float width, float baseline,
                     const Palette& colors, float unit, float alpha, float flash) {
    const int n = int(half.size());
    const int total = 2 * n;
    const float left = width * .05f, right = width * .95f;
    const float barWidth = std::max((right - left) / float(total) * .6f, 2.f * unit);
    SkPathBuilder bars;
    for (int i = 0; i < total; ++i) {
        const int band = i < n ? n - 1 - i : i - n;
        const float x = linearX(i, total, left, right), hgt = std::max(half[std::size_t(band)], 3.f * unit);
        bars.addRect(SkRect::MakeLTRB(x - barWidth * .5f, baseline - hgt, x + barWidth * .5f, baseline + hgt * .85f));
    }
    const SkPath barPath = bars.detach();
    SkPaint fill;
    fill.setAntiAlias(true);
    fill.setBlendMode(SkBlendMode::kPlus);
    fill.setColor4f(withAlpha(colors.fill, alpha * (.16f + .1f * flash)));
    canvas.drawPath(barPath, fill);
    strokeHot(canvas, barPath, mix(colors.glow, colors.core, .2f), 2.f * unit, alpha, .8f);
    SkPathBuilder axis;
    axis.moveTo(0, baseline);
    axis.lineTo(width, baseline);
    strokeHot(canvas, axis.detach(), colors.core, 2.f * unit, alpha * (.8f + .2f * flash), .95f);
}
} // namespace

void drawNeonRing(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha) {
    const auto colors = palette(visualizer.scheme);
    const float unit = std::min(width, height) / 1080.f;
    const SkPoint center{width * .5f, height * .5f};
    drawBackground(canvas, colors, frame, tMs, center, width, height, unit, alpha, visualizer.background);
    const float flash = std::clamp(frame.pulse, 0.f, 1.f);
    const bool circular = visualizer.variant == VisualizerVariant::Default
        || visualizer.variant == VisualizerVariant::CircularBands;
    const bool spikes = visualizer.variant == VisualizerVariant::Default
        || visualizer.variant == VisualizerVariant::LinearSpikes;
    const float radius = (circular && spikes ? 300.f : 330.f) * unit * (1.f + .035f * flash);
    const float rotation = float(tMs) * .00002f; // a slow turn, about 7° per minute
    auto half = displayHeights(frame.bands, circular ? (spikes ? 20 : 30) : (spikes ? 16 : 36),
                               (circular ? 190.f : 230.f) * unit, visualizer.intensity);
    {
        // Like the template's spectrum: tall bands stand out and the rest settles near the base.
        float mean = 0.f;
        for (float h : half) mean += h;
        mean /= float(std::max<std::size_t>(half.size(), 1));
        for (float& h : half) h = std::max(h - (spikes ? 1.f : .8f) * mean, 0.f) * (spikes ? 2.8f : 2.3f);
    }
    const float diagonal = std::hypot(width, height);
    const SkMatrix camera = cameraMatrix(tMs, frame, center, unit, .03f, 12.f, .6f);
    // Like the template's particle systems, the splinters and panes start sparse and build up.
    const float warm = std::clamp(float(tMs - visualizer.startMs - 2500) / 6000.f, 0.f, 1.f);

    {
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.concat(camera);
    if (circular) {
        // Light from behind the ring, deep red-pink, swelling with the bass.
        SkPaint glow;
        glow.setBlendMode(SkBlendMode::kPlus);
        glow.setShader(radial(center, radius * 1.9f,
                              {withAlpha(colors.fill, alpha * (.14f + .12f * frame.low + .08f * flash)),
                               withAlpha(colors.fill, alpha * (.05f + .04f * frame.low)), withAlpha(colors.fill, 0.f)},
                              {0.f, .45f, 1.f}));
        canvas.drawPaint(glow);
        drawRadialStreaks(canvas, colors, half, center, radius, rotation, unit, alpha * (spikes ? .55f : 1.f));
        if (spikes) drawGlassPanes(canvas, colors, frame, tMs, center, radius, diagonal * .35f, unit, alpha, warm);
    }
    else drawLightColumns(canvas, colors, half, width * .03f, width * .97f, center.y(), height, unit, alpha);
    if (circular && visualizer.cover) drawCover(canvas, *visualizer.cover, center, radius * .82f, alpha);
    {
        LensLayer lens(canvas, tMs, center, unit, alpha * (.10f + .25f * flash), 0.f);
        {
            // The crystal ring keeps orange-gold lines inside a red-pink halo.
            BloomLayer bloom(canvas, unit, 1.15f + .35f * flash, circular && spikes ? 1.6f : 1.4f,
                             circular && spikes ? withAlpha(mix(colors.core, colors.fill, .55f), .9f)
                                                : withAlpha(mix(colors.core, colors.glow, .5f), .9f));
            if (circular) {
                drawSplinters(canvas, colors, frame, tMs, unit, diagonal * (spikes ? .5f : .36f), alpha, warm, !spikes,
                              [&](const auto& h, SkPoint& start, SkPoint& direction) {
                                  const float angle = h(1) * 2.f * kPi;
                                  start = polar(center, radius * (1.f + .25f * h(2)), angle);
                                  direction = {std::cos(angle), std::sin(angle)};
                              });
            } else {
                drawSplinters(canvas, colors, frame, tMs, unit, height * .6f, alpha, warm, !spikes,
                              [&](const auto& h, SkPoint& start, SkPoint& direction) {
                                  start = {width * (.03f + .94f * h(1)), center.y()};
                                  const float tilt = (h(2) - .5f) * 1.1f;
                                  const float up = h(4) < .5f ? -1.f : 1.f;
                                  direction = {std::sin(tilt), up * std::cos(tilt)};
                              });
            }
            switch (visualizer.variant) {
            case VisualizerVariant::CircularBands:
                drawCircularBands(canvas, half, center, radius, rotation, colors, unit, alpha, flash);
                break;
            case VisualizerVariant::LinearSpikes:
                drawLinearSpikes(canvas, half, width, center.y(), colors, unit, alpha, flash);
                break;
            case VisualizerVariant::LinearBands:
                drawLinearBands(canvas, half, width, center.y(), colors, unit, alpha, flash);
                break;
            default:
                drawLatticeRing(canvas, frame, center, radius, rotation, colors, unit, alpha, flash,
                                visualizer.intensity, tMs);
                break;
            }
        }
        lens.finish();
    }
    }
    if (visualizer.progress) {
        drawProgressBar(canvas, progressAt(visualizer, tMs), width * .03f, width * .97f, height * .935f, colors.core,
                        colors.glow, unit, alpha);
    }
}

} // namespace subtitle::skia::viz
