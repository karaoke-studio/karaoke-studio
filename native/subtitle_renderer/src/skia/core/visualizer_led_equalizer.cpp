// Preset "led_equalizer" (modelled on template 1, "Music Visualizator"): six
// spectrum styles over a shared stage of coloured light rays, slowly tumbling
// translucent squares, drifting dust and a flare behind the logo.
//   default          striped bars standing on a baseline
//   fine_lines       a dense row of thin lines
//   mountain         a filled, smoothed spectrum
//   particle_stream  a band of light with dots riding the waveform
//   radial_lines     a ring of thin rays with a dotted inner ring
//   radial_segments  a ring of stacked arc segments
// An optional cover sits under the spectrum, so the spectrum stays visible over it.
#include "visualizer_kit.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkMaskFilter.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"

#include <algorithm>
#include <array>
#include <cmath>

namespace subtitle::skia::viz {
namespace {

struct Palette {
    SkColor4f main, core, deep;
};

Palette palette(VisualizerScheme scheme, VisualizerVariant variant) {
    const auto make = [](std::uint32_t main, std::uint32_t core) {
        return Palette{rgb(main), rgb(core), mix(rgb(main), rgb(0x000000), .82f)};
    };
    switch (scheme) {
    case VisualizerScheme::Gold: return make(0xffa62a, 0xfff0c0);
    case VisualizerScheme::Emerald: return make(0x22e6a0, 0xd8fff0);
    case VisualizerScheme::Ruby: return make(0xff2f45, 0xffd8dc);
    case VisualizerScheme::Violet: return make(0x9c5cff, 0xeee2ff);
    case VisualizerScheme::Rose: return make(0xff45c0, 0xffe0f4);
    case VisualizerScheme::Default: break;
    }
    // Each style keeps the colour it has in the template.
    switch (variant) {
    case VisualizerVariant::FineLines: return make(0xff2ad4, 0xffd8f6);
    case VisualizerVariant::Mountain: return make(0xff8c1a, 0xfff2b8);
    case VisualizerVariant::ParticleStream: return make(0x2cff6a, 0xd8ffe2);
    case VisualizerVariant::RadialLines: return make(0xff2638, 0xffd0c8);
    case VisualizerVariant::RadialSegments: return make(0x2f80ff, 0xd8ecff);
    default: return make(0x14c4ff, 0xd0f6ff);
    }
}

// Like the template, only bands standing out from the rest rise far: the average level is
// taken off and the remainder stretched, with a small floor so quiet bands still show. The
// analysis lifts the highs by 3 dB per octave; the template's spectrum leans the other way,
// lows tallest, so part of that lift is taken back here.
std::vector<float> contrasted(const std::vector<float>& bands, int count, float intensity, float floor,
                              float limit) {
    std::vector<float> heights = displayHeights(bands, count, 1.f, intensity);
    const std::size_t n = heights.size();
    float mean = 0.f;
    for (std::size_t i = 0; i < n; ++i) {
        heights[i] *= 1.1f - .25f * float(i) / float(std::max<std::size_t>(n - 1, 1));
        mean += heights[i];
    }
    mean /= float(std::max<std::size_t>(n, 1));
    const float base = .5f * mean;
    for (float& h : heights) {
        const float u = std::clamp((h - base) / std::max(1.f - base, .05f), 0.f, 1.f);
        h = floor + (limit - floor) * std::pow(u, 2.4f);
    }
    return heights;
}

bool radialShape(VisualizerVariant variant) {
    return variant == VisualizerVariant::RadialLines || variant == VisualizerVariant::RadialSegments;
}

// The dark base, only when the preset supplies the background.
void drawBase(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint focus, float width,
              float height, float alpha) {
    SkPaint paint;
    paint.setShader(radial(focus, std::hypot(width, height) * .7f,
                           {withAlpha(mix(colors.deep, colors.main, .12f + .1f * frame.low), alpha),
                            withAlpha(mix(colors.deep, rgb(0x000000), .6f), alpha), withAlpha(rgb(0x000000), alpha)},
                           {0.f, .45f, 1.f}));
    canvas.drawPaint(paint);
}

// Rays, tumbling squares and dust: light added over whatever background is underneath, so they
// also show on the user's own image or video.
void drawAtmosphere(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint focus,
                    float width, float height, float unit, float alpha) {
    const float diagonal = std::hypot(width, height);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    // A coloured haze around the light source, gone before the corners so a layer over the
    // user's own background stays clear at the edges.
    paint.setShader(radial(focus, width * .5f,
                           {withAlpha(colors.main, alpha * (.2f + .1f * frame.low)),
                            withAlpha(colors.main, alpha * .07f), withAlpha(colors.main, 0.f)},
                           {0.f, .45f, 1.f}));
    canvas.drawPaint(paint);
    // Light rays fanning out from behind the logo.
    const double seconds = double(tMs) / 1000.0;
    constexpr int kRays = 30;
    for (int ray = 0; ray < kRays; ++ray) {
        const auto h = [ray](std::uint32_t salt) { return hash01(std::uint32_t(ray), 0x4a75u ^ salt); };
        const float angle = (float(ray) + h(1) * .6f) / float(kRays) * 2.f * kPi + float(seconds) * .03f;
        const float spread = (1.f + 3.5f * h(2)) * kPi / 180.f;
        const float pulse = .5f + .5f * std::sin(float(seconds) * (.6f + h(3)) + h(4) * 6.28f);
        const float strength = alpha * (.07f + .16f * h(5)) * (.4f + .6f * pulse) * (.55f + .9f * frame.low);
        SkPathBuilder wedge;
        wedge.moveTo(focus);
        wedge.lineTo(polar(focus, diagonal, angle - spread));
        wedge.lineTo(polar(focus, diagonal, angle + spread));
        wedge.close();
        paint.setShader(radial(focus, diagonal * .75f,
                               {withAlpha(mix(colors.main, colors.core, .2f), strength),
                                withAlpha(colors.main, strength * .5f), withAlpha(colors.main, 0.f)},
                               {0.f, .22f, .55f}));
        canvas.drawPath(wedge.detach(), paint);
    }
    // A coloured glow around the light source.
    paint.setShader(radial(focus, height * .55f,
                           {withAlpha(colors.main, alpha * (.3f + .25f * frame.low)),
                            withAlpha(colors.main, alpha * (.08f + .06f * frame.low)), withAlpha(colors.main, 0.f)},
                           {0.f, .35f, 1.f}));
    canvas.drawCircle(focus, height * .55f, paint);
    paint.setShader(nullptr);
    // Translucent blocks tumbling slowly in the dark: soft filled faces with a faint rim.
    for (int index = 0; index < 16; ++index) {
        const auto h = [index](std::uint32_t salt) { return hash01(std::uint32_t(index), 0x5c0bu ^ salt); };
        const SkPoint at{width * (h(1) + .04f * smoothNoise(seconds * .05, 40u + index)),
                         height * (h(2) + .05f * smoothNoise(seconds * .04, 80u + index))};
        const float size = (30.f + 70.f * h(3)) * unit;
        const float turn = h(4) * 360.f + float(seconds) * (6.f + 12.f * h(5)) * (h(6) < .5f ? -1.f : 1.f);
        const float flatten = .35f + .65f * std::abs(std::cos(h(7) * 6.28f + float(seconds) * (.15f + .25f * h(8))));
        const float strength = alpha * (.12f + .14f * h(9)) * (.7f + .5f * frame.level);
        SkAutoCanvasRestore keep(&canvas, true);
        canvas.translate(at.x(), at.y());
        canvas.rotate(turn);
        canvas.scale(flatten, 1.f);
        const SkRect block = SkRect::MakeLTRB(-size, -size, size, size);
        SkPaint face;
        face.setAntiAlias(true);
        face.setBlendMode(SkBlendMode::kPlus);
        face.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, (1.f + 5.f * h(10)) * unit));
        face.setColor4f(withAlpha(mix(colors.main, colors.deep, .45f), strength));
        canvas.drawRect(block, face);
        face.setStyle(SkPaint::kStroke_Style);
        face.setStrokeWidth(2.f * unit);
        face.setColor4f(withAlpha(colors.main, strength * .6f));
        canvas.drawRect(block, face);
    }
    // Small glowing triangles drifting up.
    const double drift = motionClock(tMs, frame, .8f);
    forEachParticle(40, drift, 9.f, .5f, 0x71a3u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        Shard bit;
        bit.seed = p.seed;
        bit.center = {width * h(1), height * (1.05f - 1.15f * p.age)};
        bit.size = (5.f + 14.f * h(2) * h(2)) * unit;
        bit.turn = h(3) * 6.28f + p.age * 4.f;
        bit.tilt = h(4) * 6.28f + p.age * 7.f;
        bit.alpha = alpha * std::sin(p.age * kPi) * (.35f + .5f * h(5));
        drawShard(canvas, bit, colors.main, colors.main);
    });
    // Dust.
    const double clock = motionClock(tMs, frame, 1.f);
    forEachParticle(70, clock, 6.f, .5f, 0xd057u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const SkPoint at{width * h(1), height * (1.05f - 1.1f * p.age * (.5f + .5f * h(2)))};
        drawHotDot(canvas, at, (1.f + 2.f * h(3)) * unit, colors.main,
                   alpha * std::sin(p.age * kPi) * (.2f + .4f * h(4)));
    });
    drawStarFlare(canvas, focus, colors.main, unit, alpha * (.35f + .5f * frame.low + .3f * frame.pulse), tMs, 1.3f);
}

// The baseline under the linear styles, with the progress dot riding it.
void drawBaseline(SkCanvas& canvas, const Palette& colors, float y, float width, float progress, bool showProgress,
                  float unit, float alpha) {
    SkPathBuilder line;
    line.moveTo(0, y);
    line.lineTo(width, y);
    strokeHot(canvas, line.detach(), colors.core, 1.6f * unit, alpha * .9f, .9f);
    if (showProgress) drawHotDot(canvas, {width * progress, y}, 5.f * unit, colors.core, alpha);
}

void drawStripedBars(SkCanvas& canvas, const Palette& colors, const std::vector<float>& h, float baseline,
                     float width, float unit, float alpha) {
    const int count = int(h.size());
    const float pitch = width / float(count), gap = 9.f * unit;
    const float stripe = 5.f * unit, step = 9.f * unit;
    SkPathBuilder stripes, tops;
    for (int i = 0; i < count; ++i) {
        const float x0 = float(i) * pitch + gap * .5f, x1 = float(i + 1) * pitch - gap * .5f;
        const int rows = std::max(int(h[std::size_t(i)] / step), 1);
        for (int row = 0; row < rows; ++row) {
            const float y = baseline - 3.f * unit - float(row) * step;
            (row == rows - 1 ? tops : stripes).addRect(SkRect::MakeLTRB(x0, y - stripe, x1, y));
        }
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setColor4f(withAlpha(colors.main, alpha * .62f));
    canvas.drawPath(stripes.detach(), paint);
    paint.setColor4f(withAlpha(mix(colors.main, colors.core, .5f), alpha * .9f));
    canvas.drawPath(tops.detach(), paint);
}

void drawFineLines(SkCanvas& canvas, const Palette& colors, const std::vector<float>& h, float baseline, float width,
                   float unit, float alpha) {
    const int count = int(h.size());
    SkPathBuilder lines;
    for (int i = 0; i < count; ++i) {
        const float x = (float(i) + .5f) * width / float(count);
        lines.moveTo(x, baseline);
        lines.lineTo(x, baseline - std::max(h[std::size_t(i)], 2.f * unit));
    }
    strokeHot(canvas, lines.detach(), colors.main, 2.4f * unit, alpha, .6f);
}

void drawMountain(SkCanvas& canvas, const Palette& colors, const std::vector<float>& h, float baseline, float width,
                  float unit, float alpha) {
    const int count = int(h.size());
    SkPathBuilder ridge;
    const auto point = [&](int i) {
        return SkPoint{width * float(i) / float(count - 1), baseline - h[std::size_t(std::clamp(i, 0, count - 1))]};
    };
    ridge.moveTo(point(0));
    for (int i = 0; i + 1 < count; ++i) {
        // Catmull-Rom through the band tops.
        const SkPoint p0 = point(i - 1), p1 = point(i), p2 = point(i + 1), p3 = point(i + 2);
        ridge.cubicTo({p1.x() + (p2.x() - p0.x()) / 6.f, p1.y() + (p2.y() - p0.y()) / 6.f},
                      {p2.x() - (p3.x() - p1.x()) / 6.f, p2.y() - (p3.y() - p1.y()) / 6.f}, p2);
    }
    const SkPath top = ridge.snapshot();
    ridge.lineTo(width, baseline);
    ridge.lineTo(0, baseline);
    ridge.close();
    float peak = 0.f;
    for (float v : h) peak = std::max(peak, v);
    SkPaint fill;
    fill.setAntiAlias(true);
    fill.setBlendMode(SkBlendMode::kPlus);
    fill.setShader(linear({0, baseline - std::max(peak, 40.f * unit)}, {0, baseline},
                          {withAlpha(colors.core, alpha * .95f), withAlpha(mix(colors.core, colors.main, .4f), alpha * .8f),
                           withAlpha(colors.main, alpha * .55f)},
                          {0.f, .5f, 1.f}));
    canvas.drawPath(ridge.detach(), fill);
    strokeHot(canvas, top, colors.core, 2.2f * unit, alpha, .9f);
}

void drawParticleStream(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float y,
                        float width, float unit, float alpha, float intensity) {
    // A soft band of light the dots ride in.
    SkPaint band;
    band.setBlendMode(SkBlendMode::kPlus);
    band.setShader(linear({0, y - 70.f * unit}, {0, y + 70.f * unit},
                          {withAlpha(colors.main, 0.f), withAlpha(colors.main, alpha * (.05f + .06f * frame.level)),
                           withAlpha(colors.main, 0.f)},
                          {0.f, .5f, 1.f}));
    canvas.drawRect(SkRect::MakeLTRB(0, y - 70.f * unit, width, y + 70.f * unit), band);
    SkPathBuilder rails;
    for (float offset : {-28.f, 28.f}) {
        rails.moveTo(0, y + offset * unit);
        rails.lineTo(width, y + offset * unit);
    }
    strokeHot(canvas, rails.detach(), colors.main, 1.4f * unit, alpha * .7f, .5f);
    const int points = int(frame.waveform.size());
    const int bands = int(frame.bands.size());
    const double clock = motionClock(tMs, frame, 1.2f);
    forEachParticle(260, clock, 3.5f, .4f, 0x9a11u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float u = std::fmod(h(1) + p.age * (.25f + .35f * h(2)), 1.f); // drifting right
        const float wave = points ? frame.waveform[std::size_t(std::min(int(u * float(points)), points - 1))] : 0.f;
        const float energy = bands ? frame.bands[std::size_t(std::min(int(u * float(bands)), bands - 1))] : 0.f;
        const float spread = (wave * 160.f + (h(3) - .5f) * (120.f + 520.f * energy) * h(6)) * unit * intensity;
        drawHotDot(canvas, {width * u, y + spread}, (1.f + 2.2f * h(4)) * unit, colors.main,
                   alpha * std::sin(p.age * kPi) * (.35f + .65f * h(5)));
    });
}

void drawRadialLines(SkCanvas& canvas, const Palette& colors, const std::vector<float>& h, SkPoint center,
                     float radius, float unit, float alpha) {
    const int half = int(h.size());
    const int count = 2 * half;
    SkPathBuilder rays;
    for (int i = 0; i < count; ++i) {
        const float a = -kPi * .5f + (float(i) + .5f) / float(count) * 2.f * kPi;
        const float len = std::max(h[std::size_t(i < half ? i : count - 1 - i)], 3.f * unit);
        rays.moveTo(polar(center, radius, a));
        rays.lineTo(polar(center, radius + len, a));
    }
    strokeHot(canvas, rays.detach(), colors.main, 2.6f * unit, alpha, .6f);
    for (int i = 0; i < 120; ++i) {
        const float a = float(i) / 120.f * 2.f * kPi;
        drawHotDot(canvas, polar(center, radius * .9f, a), 1.8f * unit, mix(colors.main, colors.core, .4f), alpha * .8f);
    }
}

void drawRadialSegments(SkCanvas& canvas, const Palette& colors, const std::vector<float>& h, SkPoint center,
                        float radius, float unit, float alpha) {
    const int half = int(h.size());
    const int count = 2 * half;
    const float step = 360.f / float(count);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeWidth(7.f * unit);
    // A faint track, so the ring reads even when the music is quiet.
    paint.setColor4f(withAlpha(colors.main, alpha * .18f));
    canvas.drawCircle(center, radius - 9.f * unit, paint);
    for (int i = 0; i < count; ++i) {
        const int rows = int((h[std::size_t(i < half ? i : count - 1 - i)] - 10.f * unit) / (11.f * unit));
        const float start = -90.f + float(i) * step + step * .15f;
        for (int row = 0; row < rows; ++row) {
            const float r = radius + float(row) * 11.f * unit;
            const SkRect oval = SkRect::MakeLTRB(center.x() - r, center.y() - r, center.x() + r, center.y() + r);
            paint.setColor4f(withAlpha(row == rows - 1 ? colors.core : colors.main, alpha * (row == rows - 1 ? 1.f : .8f)));
            canvas.drawArc(oval, start, step * .7f, false, paint);
        }
    }
}
} // namespace

void drawLedEqualizer(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                      float width, float height, float alpha) {
    const VisualizerVariant shape = visualizer.variant;
    const auto colors = palette(visualizer.scheme, shape);
    const float unit = std::min(width, height) / 1080.f;
    const bool radialStyle = radialShape(shape);
    const SkPoint focus{width * .5f, height * (radialStyle ? .5f : .4f)};
    if (visualizer.background) drawBase(canvas, colors, frame, focus, width, height, alpha);
    drawAtmosphere(canvas, colors, frame, tMs, focus, width, height, unit, alpha);

    const SkMatrix camera = cameraMatrix(tMs, frame, focus, unit, .02f, 6.f, .3f);
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.concat(camera);
    // The cover first: it must not hide the spectrum.
    if (visualizer.cover) drawCover(canvas, *visualizer.cover, focus, height * (radialStyle ? .3f : .16f), alpha);
    const float progress = progressAt(visualizer, tMs);
    const float baseline = height * .72f;
    {
        BloomLayer bloom(canvas, unit, 1.f + .35f * frame.pulse, 1.2f, withAlpha(colors.main, .6f));
        switch (shape) {
        case VisualizerVariant::FineLines:
            drawFineLines(canvas, colors,
                          contrasted(frame.bands, 160, visualizer.intensity, height * .04f, height * .62f),
                          baseline, width, unit, alpha);
            drawBaseline(canvas, colors, baseline, width, progress, visualizer.progress, unit, alpha);
            break;
        case VisualizerVariant::Mountain:
            drawMountain(canvas, colors,
                         contrasted(frame.bands, 90, visualizer.intensity, height * .04f, height * .55f),
                         baseline,
                         width, unit, alpha);
            drawBaseline(canvas, colors, baseline, width, progress, visualizer.progress, unit, alpha);
            break;
        case VisualizerVariant::ParticleStream:
            drawParticleStream(canvas, colors, frame, tMs, height * .47f, width, unit, alpha, visualizer.intensity);
            if (visualizer.progress)
                drawHotDot(canvas, {width * progress, height * .47f}, 6.f * unit, colors.core, alpha);
            break;
        case VisualizerVariant::RadialLines:
            drawRadialLines(canvas, colors,
                            contrasted(frame.bands, 90, visualizer.intensity, 3.f * unit, height * .2f),
                            focus,
                            height * .36f, unit, alpha);
            break;
        case VisualizerVariant::RadialSegments:
            drawRadialSegments(canvas, colors,
                               contrasted(frame.bands, 24, visualizer.intensity, 0.f, height * .16f),
                               focus, height * .44f, unit, alpha);
            break;
        default:
            drawStripedBars(canvas, colors,
                            contrasted(frame.bands, 18, visualizer.intensity, height * .07f, height * .7f),
                            baseline, width, unit, alpha);
            drawBaseline(canvas, colors, baseline, width, progress, visualizer.progress, unit, alpha);
            break;
        }
    }
    if (radialStyle && visualizer.progress) {
        drawProgressArc(canvas, progress, focus, height * (shape == VisualizerVariant::RadialLines ? .31f : .39f),
                        withAlpha(colors.core, .15f), colors.main, unit, alpha);
    }
}

} // namespace subtitle::skia::viz
