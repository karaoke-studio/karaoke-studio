// Preset "led_equalizer" (modelled on template 1, "Music Visualizator"): six
// spectrum styles over a shared stage of slowly tumbling translucent blocks,
// small drifting shards and dust.
//   default          striped bars standing on a baseline
//   fine_lines       a dense row of thin lines under the outline of the spectrum, with a soft glow
//   mountain         a filled spectrum of rounded peaks, cream at the ends and lilac in the middle
//   particle_stream  a band of light with strands of dots spread by the spectrum
//   radial_lines     a ring of thin rays around a ring of embers
//   radial_segments  a HUD: stacked arcs on top, tick arcs at the sides, a fan below
// Like AE's Audio Spectrum, most of a row stays low and only a few columns reach the top.
// An optional cover sits under the spectrum, so the spectrum stays visible over it.
#include "visualizer_kit.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkMaskFilter.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"

#include <algorithm>
#include <array>
#include <cmath>

namespace subtitle::skia::viz {
namespace {

struct Palette {
    SkColor4f main, core, tip, deep;
};

Palette palette(VisualizerScheme scheme, VisualizerVariant variant) {
    const auto make = [](std::uint32_t main, std::uint32_t core, std::uint32_t tip, std::uint32_t deep) {
        return Palette{rgb(main), rgb(core), rgb(tip), rgb(deep)};
    };
    const auto scheme_only = [](std::uint32_t main, std::uint32_t core) {
        return Palette{rgb(main), rgb(core), mix(rgb(main), rgb(core), .35f), mix(rgb(main), rgb(0x000000), .82f)};
    };
    switch (scheme) {
    case VisualizerScheme::Gold: return scheme_only(0xffa62a, 0xfff0c0);
    case VisualizerScheme::Emerald: return scheme_only(0x22e6a0, 0xd8fff0);
    case VisualizerScheme::Ruby: return scheme_only(0xff2f45, 0xffd8dc);
    case VisualizerScheme::Violet: return scheme_only(0x9c5cff, 0xeee2ff);
    case VisualizerScheme::Rose: return scheme_only(0xff45c0, 0xffe0f4);
    case VisualizerScheme::Default: break;
    }
    // Each style keeps the colours it has in the template.
    switch (variant) {
    case VisualizerVariant::FineLines: return make(0xff2ad4, 0xffd8f6, 0xff4ce6, 0x480a3e);
    case VisualizerVariant::Mountain: return make(0xff3a1c, 0xffeec4, 0xf49ce4, 0x3a0808);
    case VisualizerVariant::ParticleStream: return make(0x2cff5a, 0xe8ffd0, 0x9cff4a, 0x041e0a);
    case VisualizerVariant::RadialLines: return make(0xff2234, 0xffd0c8, 0xff3cc8, 0x4a0a0e);
    case VisualizerVariant::RadialSegments: return make(0x2a6cff, 0xd8ecff, 0x38a8ff, 0x0c1c52);
    default: return make(0x1a86ff, 0xd0f6ff, 0x1ef0ff, 0x0e1650);
    }
}

// A row of `count` columns read across the analysis bands, the lows given only a little more room.
// Columns sharing a band flicker on their own, as the bins of AE's Audio Spectrum do, so the
// row breaks into separate peaks; `tilt` leans it back down towards the highs, which the
// analysis evens out.
std::vector<float> spectrumRow(const std::vector<float>& bands, int count, float intensity, int tMs,
                               float tilt = .35f, float jag = .35f) {
    std::vector<float> out(static_cast<std::size_t>(std::max(count, 1)), 0.f);
    const int n = int(bands.size());
    if (n == 0) return out;
    const double seconds = double(tMs) / 1000.0;
    for (int i = 0; i < count; ++i) {
        const float x = (float(i) + .5f) / float(count);
        // The top bands, above about 7 kHz, are left off: they are mostly air and would leave the
        // right of every row asleep.
        const float f = std::pow(x, 1.1f) * float(n - 1) * .85f;
        const int j = int(f);
        const float t = f - float(j);
        const float v = bands[std::size_t(j)] * (1.f - t) + bands[std::size_t(std::min(j + 1, n - 1))] * t;
        const float flicker = 1.f - jag * (.5f + .5f * smoothNoise(seconds * 6.0, 4100u + std::uint32_t(i)));
        out[std::size_t(i)] = std::clamp(v * (1.f - tilt * x) * flicker * intensity, 0.f, 1.f);
    }
    return out;
}

// Spread a row so the columns standing out from the rest rise far and the others settle lower:
// part of the median is taken off and the remainder stretched to the loudest column. The whole
// row stays low while the music is quiet.
std::vector<float> peaked(std::vector<float> values, float floor, float limit, float curve = 1.3f,
                          float keep = .6f) {
    if (values.empty()) return values;
    std::vector<float> sorted = values;
    std::nth_element(sorted.begin(), sorted.begin() + std::ptrdiff_t(sorted.size() / 2), sorted.end());
    const float median = sorted[sorted.size() / 2];
    const float peak = *std::max_element(values.begin(), values.end());
    const float gate = std::clamp(peak * 1.3f, .25f, 1.f);
    const float base = keep * median;
    for (float& v : values) {
        const float u = std::clamp((v - base) / std::max(peak - base, .15f), 0.f, 1.f);
        v = floor + (limit - floor) * std::pow(u, curve) * gate;
    }
    return values;
}

std::vector<float> smoothed(const std::vector<float>& values, int reach) {
    const int n = int(values.size());
    std::vector<float> out(values.size(), 0.f);
    for (int i = 0; i < n; ++i) {
        float sum = 0.f, weight = 0.f;
        for (int k = -reach; k <= reach; ++k) {
            const int j = std::clamp(i + k, 0, n - 1);
            const float w = std::exp(-float(k * k) / float(std::max(reach * reach, 1)) * 1.5f);
            sum += values[std::size_t(j)] * w;
            weight += w;
        }
        out[std::size_t(i)] = sum / weight;
    }
    return out;
}

// Fine lines follow the outline of the spectrum, loud lows to the left falling away to the right,
// and every line jitters a little on its own under that outline.
std::vector<float> fineLineHeights(const std::vector<float>& bands, float intensity, int tMs, float unit,
                                   float reach) {
    constexpr int kLines = 170;
    std::vector<float> outline =
        peaked(smoothed(spectrumRow(bands, kLines, intensity, tMs, .1f, 0.f), 1), 12.f * unit, reach * .88f, 2.6f, .6f);
    const double seconds = double(tMs) / 1000.0;
    for (int i = 0; i < kLines; ++i) {
        const float jitter = .5f + .5f * smoothNoise(seconds * 9.0, 5200u + std::uint32_t(i));
        float& v = outline[std::size_t(i)];
        v = std::max(v * (.5f + .5f * jitter), 3.f * unit);
    }
    return outline;
}

// A soft glow standing on the baseline under the loud stretches of a row: one gradient ellipse
// per stretch, sized by the tallest column in it. Gradients cost far less than blurring the row.
void drawRowGlow(SkCanvas& canvas, const std::vector<float>& h, float baseline, float width, SkColor4f color,
                 float unit, float alpha) {
    constexpr int kStretches = 12;
    const int count = int(h.size());
    if (count == 0 || alpha <= .002f) return;
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    const float pitch = width / float(kStretches);
    for (int k = 0; k < kStretches; ++k) {
        float tallest = 0.f;
        for (int i = k * count / kStretches; i < (k + 1) * count / kStretches; ++i)
            tallest = std::max(tallest, h[std::size_t(i)]);
        const SkPoint at{(float(k) + .5f) * pitch, baseline};
        if (tallest < 12.f * unit) continue;
        const float rx = pitch * 1.2f, ry = tallest * 1.15f + 30.f * unit;
        SkMatrix squash = SkMatrix::Scale(1.f, ry / rx);
        squash.postTranslate(0, at.y() * (1.f - ry / rx));
        paint.setShader(radial(at, rx,
                               {withAlpha(color, alpha * .55f), withAlpha(color, alpha * .22f), withAlpha(color, 0.f)},
                               {0.f, .45f, 1.f}, &squash));
        // The glow stops at the baseline, where the row's own line is drawn.
        canvas.drawRect(SkRect::MakeLTRB(at.x() - rx, at.y() - ry, at.x() + rx, at.y()), paint);
    }
}

bool radialShape(VisualizerVariant variant) {
    return variant == VisualizerVariant::RadialLines || variant == VisualizerVariant::RadialSegments;
}

// The dark base, only when the preset supplies the background: brightest along the baseline
// (or round the ring), falling to black at the top and the corners.
void drawBase(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, SkPoint focus, bool radialStyle,
              float lift, float width, float height, float alpha) {
    SkPaint paint;
    const SkColor4f lit = mix(colors.deep, colors.main, lift * (.2f + .08f * frame.low));
    if (radialStyle) {
        paint.setShader(radial(focus, std::hypot(width, height) * .6f,
                               {withAlpha(lit, alpha), withAlpha(mix(colors.deep, rgb(0x000000), .3f), alpha),
                                withAlpha(rgb(0x000000), alpha)},
                               {0.f, .55f, 1.f}));
    } else {
        paint.setShader(linear({0, 0}, {0, height},
                               {withAlpha(mix(colors.deep, rgb(0x000000), .55f), alpha), withAlpha(lit, alpha),
                                withAlpha(mix(colors.deep, rgb(0x000000), .4f), alpha)},
                               {0.f, focus.y() / height, 1.f}));
    }
    canvas.drawPaint(paint);
    // Vignette.
    paint.setShader(radial({width * .5f, height * .5f}, std::hypot(width, height) * .55f,
                           {withAlpha(rgb(0x000000), 0.f), withAlpha(rgb(0x000000), 0.f),
                            withAlpha(rgb(0x000000), alpha * .6f)},
                           {0.f, .55f, 1.f}));
    canvas.drawPaint(paint);
}

// Glow, tumbling blocks, shards and dust: light added over whatever background is underneath,
// so they also show on the user's own image or video.
// A cube seen at an angle, its three faces facing the viewer shaded apart, slightly out of focus.
void drawCube(SkCanvas& canvas, SkPoint at, float size, float yaw, float pitch, SkColor4f color, float strength,
              float blur, float unit) {
    const float cy = std::cos(yaw), sy = std::sin(yaw), cp = std::cos(pitch), sp = std::sin(pitch);
    const auto turn = [&](float x, float y, float z) {
        const float y1 = y * cp - z * sp, z1 = y * sp + z * cp;
        return std::array<float, 3>{x * cy + z1 * sy, y1, -x * sy + z1 * cy};
    };
    std::array<std::array<float, 3>, 8> v{};
    for (int i = 0; i < 8; ++i) v[std::size_t(i)] = turn(i & 1 ? 1.f : -1.f, i & 2 ? 1.f : -1.f, i & 4 ? 1.f : -1.f);
    constexpr std::array<std::array<int, 4>, 6> kFaces{{{0, 1, 3, 2}, {4, 5, 7, 6}, {0, 1, 5, 4},
                                                         {2, 3, 7, 6}, {0, 2, 6, 4}, {1, 3, 7, 5}}};
    constexpr std::array<std::array<float, 3>, 6> kNormals{{{0, 0, -1}, {0, 0, 1}, {0, -1, 0},
                                                             {0, 1, 0}, {-1, 0, 0}, {1, 0, 0}}};
    SkPaint face;
    face.setAntiAlias(true);
    face.setBlendMode(SkBlendMode::kPlus);
    if (blur > .5f) face.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, blur));
    SkPathBuilder edges;
    for (std::size_t f = 0; f < kFaces.size(); ++f) {
        const auto n = turn(kNormals[f][0], kNormals[f][1], kNormals[f][2]);
        if (n[2] <= 0.f) continue;
        // Light from the upper left, a little towards the viewer.
        const float lit = std::max(-.45f * n[0] - .65f * n[1] + .6f * n[2], 0.f);
        SkPathBuilder quad;
        for (int k = 0; k < 4; ++k) {
            const auto& p = v[std::size_t(kFaces[f][std::size_t(k)])];
            const SkPoint q{at.x() + p[0] * size, at.y() + p[1] * size};
            k == 0 ? quad.moveTo(q) : quad.lineTo(q);
            k == 0 ? edges.moveTo(q) : edges.lineTo(q);
        }
        quad.close();
        edges.close();
        face.setColor4f(withAlpha(color, strength * (.35f + .75f * lit)));
        canvas.drawPath(quad.detach(), face);
    }
    face.setMaskFilter(nullptr);
    face.setStyle(SkPaint::kStroke_Style);
    face.setStrokeWidth(1.5f * unit);
    face.setColor4f(withAlpha(color, strength * .45f));
    canvas.drawPath(edges.detach(), face);
}

void drawAtmosphere(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint focus,
                    bool radialStyle, bool cubes, float warm, float glow, float width, float height, float unit,
                    float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    // A coloured glow along the baseline or round the ring, gone before the frame edges so a
    // layer over the user's own background stays clear there.
    if (radialStyle) {
        paint.setShader(radial(focus, height * .64f,
                               {withAlpha(colors.main, alpha * .04f),
                                withAlpha(colors.main, alpha * (.13f + .08f * frame.low)), withAlpha(colors.main, 0.f)},
                               {0.f, .62f, 1.f}));
    } else {
        SkMatrix wide = SkMatrix::Scale(1.f, .42f);
        wide.postTranslate(0, focus.y() * .58f);
        paint.setShader(radial(focus, width * .5f,
                               {withAlpha(colors.main, alpha * glow * (.2f + .1f * frame.low)),
                                withAlpha(colors.main, alpha * glow * .07f), withAlpha(colors.main, 0.f)},
                               {0.f, .5f, 1.f}, &wide));
    }
    canvas.drawPaint(paint);
    paint.setShader(nullptr);
    // Translucent blocks tumbling slowly out of focus: cubes in the first style, pyramids'
    // triangular faces in the others. Like the template's, they build up over the first seconds.
    const double seconds = double(tMs) / 1000.0;
    const int blocks = 6 + int(std::lround(14.f * warm));
    for (int index = 0; index < blocks; ++index) {
        const auto h = [index](std::uint32_t salt) { return hash01(std::uint32_t(index), 0x5c0bu ^ salt); };
        const SkPoint at{width * (h(1) + .04f * smoothNoise(seconds * .05, 40u + index)),
                         height * (h(2) + .05f * smoothNoise(seconds * .04, 80u + index))};
        const float size = (40.f + 80.f * h(3)) * unit;
        const float turn = h(4) * 360.f + float(seconds) * (6.f + 12.f * h(5)) * (h(6) < .5f ? -1.f : 1.f);
        const float flatten = .35f + .65f * std::abs(std::cos(h(7) * 6.28f + float(seconds) * (.15f + .25f * h(8))));
        const float strength = alpha * (.1f + .12f * h(9)) * (.7f + .5f * frame.level);
        if (cubes) {
            drawCube(canvas, at, size * .8f, turn * kPi / 180.f, h(7) * 6.28f + float(seconds) * (.15f + .25f * h(8)),
                     mix(colors.main, colors.deep, .35f), strength * 1.2f, (1.f + 6.f * h(10)) * unit, unit);
            continue;
        }
        SkAutoCanvasRestore keep(&canvas, true);
        canvas.translate(at.x(), at.y());
        canvas.rotate(turn);
        canvas.scale(flatten, 1.f);
        SkPathBuilder outline;
        outline.moveTo(0, -size * 1.1f);
        outline.lineTo(size, size * .7f);
        outline.lineTo(-size * (.7f + .4f * h(11)), size * .6f);
        outline.close();
        const SkPath shape = outline.detach();
        SkPaint face;
        face.setAntiAlias(true);
        face.setBlendMode(SkBlendMode::kPlus);
        face.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, (1.f + 6.f * h(10)) * unit));
        face.setColor4f(withAlpha(mix(colors.main, colors.deep, .4f), strength));
        canvas.drawPath(shape, face);
        face.setStyle(SkPaint::kStroke_Style);
        face.setStrokeWidth(2.f * unit);
        face.setColor4f(withAlpha(colors.main, strength * .5f));
        canvas.drawPath(shape, face);
    }
    // Small glowing shards drifting up.
    const double drift = motionClock(tMs, frame, .8f);
    forEachParticle(40, drift, 9.f, .5f, 0x71a3u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        Shard bit;
        bit.seed = p.seed;
        bit.square = cubes;
        bit.triangle = !cubes;
        bit.center = {width * h(1), height * (1.05f - 1.15f * p.age)};
        bit.size = (4.f + 10.f * h(2) * h(2)) * unit;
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
}

// A thin line with the progress dot riding it.
void drawTrack(SkCanvas& canvas, const Palette& colors, float y, float left, float right, float progress,
               bool showProgress, float unit, float alpha) {
    SkPathBuilder line;
    line.moveTo(left, y);
    line.lineTo(right, y);
    strokeHot(canvas, line.detach(), colors.core, 1.6f * unit, alpha * .9f, .9f);
    if (showProgress) drawHotDot(canvas, {left + (right - left) * progress, y}, 6.f * unit, colors.core, alpha);
}

void drawStripedBars(SkCanvas& canvas, const Palette& colors, const std::vector<float>& h, float baseline,
                     float width, float height, float unit, float alpha) {
    const int count = int(h.size());
    const float pitch = width / float(count), gap = 10.f * unit;
    const float stripe = 7.f * unit, step = 12.f * unit;
    SkPathBuilder lit, held;
    for (int i = 0; i < count; ++i) {
        const float x0 = float(i) * pitch + gap * .5f, x1 = float(i + 1) * pitch - gap * .5f;
        const int rows = std::max(int(h[std::size_t(i)] / step), 1);
        for (int row = 0; row < rows + 2; ++row) {
            const float y = baseline - 3.f * unit - float(row) * step;
            if (y - stripe < 0) break;
            // The two stripes over each bar are the dim, slowly falling peak marks.
            (row < rows ? lit : held).addRect(SkRect::MakeLTRB(x0, y - stripe, x1, y));
        }
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    // Cyan, a little bluer at the foot.
    paint.setShader(linear({0, baseline}, {0, baseline - height * .45f},
                           {withAlpha(mix(colors.main, colors.tip, .6f), alpha * .85f), withAlpha(colors.tip, alpha * .9f)},
                           {0.f, 1.f}));
    canvas.drawPath(lit.detach(), paint);
    paint.setShader(nullptr);
    paint.setColor4f(withAlpha(mix(colors.main, colors.deep, .25f), alpha * .75f));
    canvas.drawPath(held.detach(), paint);
}

void drawFineLines(SkCanvas& canvas, const Palette& colors, const std::vector<float>& h, float baseline, float width,
                   float unit, float alpha) {
    const int count = int(h.size());
    // The glow of the template: a wash of colour under the loud stretches of lines.
    drawRowGlow(canvas, h, baseline, width, mix(colors.main, rgb(0xff1a50), .5f), unit, alpha * .45f);
    SkPathBuilder lines;
    for (int i = 0; i < count; ++i) {
        const float x = (float(i) + .5f) * width / float(count);
        lines.moveTo(x, baseline);
        lines.lineTo(x, baseline - std::max(h[std::size_t(i)], 2.f * unit));
    }
    strokeHot(canvas, lines.detach(), colors.tip, 2.f * unit, alpha, .35f);
}

void drawMountain(SkCanvas& canvas, const Palette& colors, const std::vector<float>& h, int tMs, float baseline,
                  float width, float unit, float alpha) {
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
    const SkPath body = ridge.detach();
    // Light bleeds out from behind every peak, red against the background.
    drawRowGlow(canvas, h, baseline, width, colors.main, unit, alpha * .9f);
    SkPaint fill;
    fill.setAntiAlias(true);
    const float seconds = float(tMs) / 1000.f;
    const float drift = .45f + .25f * std::sin(seconds * .23f);           // where the pink sits
    const float warmth = std::pow(.5f + .5f * std::sin(seconds * .11f - 1.5f), 3.f); // a yellow spell
    const SkColor4f cream = mix(mix(colors.core, colors.main, .1f), rgb(0xfff060), .8f * warmth);
    const SkColor4f pink = mix(colors.tip, cream, .6f * warmth);
    fill.setShader(linear({0, 0}, {width, 0},
                          {withAlpha(cream, alpha * .85f), withAlpha(mix(cream, pink, .45f), alpha * .82f),
                           withAlpha(pink, alpha * .8f), withAlpha(mix(cream, pink, .4f), alpha * .8f),
                           withAlpha(cream, alpha * .85f)},
                          {0.f, drift * .5f, drift, drift + (1.f - drift) * .55f, 1.f}));
    canvas.drawPath(body, fill);
    strokeHot(canvas, top, colors.core, 1.4f * unit, alpha * .5f, .3f);
}

void drawParticleStream(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float y,
                        float width, float unit, float alpha, float intensity) {
    // Two slim bands either side of a dark lane, and a hairline through the middle.
    SkPaint band;
    band.setAntiAlias(true);
    band.setBlendMode(SkBlendMode::kPlus);
    band.setColor4f(withAlpha(colors.main, alpha * (.1f + .03f * frame.level)));
    band.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 1.5f * unit));
    canvas.drawRect(SkRect::MakeLTRB(-10.f * unit, y - 52.f * unit, width + 10.f * unit, y - 8.f * unit), band);
    canvas.drawRect(SkRect::MakeLTRB(-10.f * unit, y + 8.f * unit, width + 10.f * unit, y + 52.f * unit), band);
    SkPathBuilder rail;
    rail.moveTo(0, y);
    rail.lineTo(width, y);
    strokeHot(canvas, rail.detach(), colors.main, 1.2f * unit, alpha * .6f, .4f);
    // Dots drawn as layered mirrored spectra: every layer reads the row from its own offset and
    // reaches its own distance, so the dots line up into strands that cross over the lane. The
    // columns flow slowly right, and a few strays are thrown further out.
    constexpr int kColumns = 96;
    const std::vector<float> spread = smoothed(
        peaked(spectrumRow(frame.bands, kColumns, intensity, tMs, .3f, .25f), 18.f * unit, 300.f * unit, 1.f, .3f), 2);
    const double seconds = double(tMs) / 1000.0;
    const float pitch = width / float(kColumns);
    const float shift = std::fmod(float(seconds) * 18.f * unit, pitch);
    // The dots stay coloured to the middle; a hot white core would read as stars.
    SkPaint dotPaint;
    dotPaint.setAntiAlias(true);
    dotPaint.setBlendMode(SkBlendMode::kPlus);
    const auto dot = [&](SkPoint at, float r, float strength) {
        dotPaint.setShader(radial(at, r * 2.6f,
                                  {withAlpha(colors.tip, strength * .5f), withAlpha(colors.tip, 0.f)}, {0.f, 1.f}));
        canvas.drawCircle(at, r * 2.6f, dotPaint);
        dotPaint.setShader(nullptr);
        dotPaint.setColor4f(withAlpha(mix(colors.tip, colors.core, .4f), std::min(strength * 1.5f, 1.f)));
        canvas.drawCircle(at, r, dotPaint);
    };
    constexpr std::array<float, 4> kReach{.05f, .3f, .65f, 1.f};
    constexpr std::array<int, 4> kOffset{11, 0, 31, 63};
    for (int column = -1; column <= kColumns; ++column) {
        const float x = (float(column) + .5f) * pitch + shift;
        const auto h = [column, seconds](std::uint32_t salt) {
            return hash01(std::uint32_t(column + 7) * 977u + std::uint32_t(seconds * 2.0), salt);
        };
        for (std::size_t layer = 0; layer < kReach.size(); ++layer) {
            const int k = ((column + kOffset[layer]) % kColumns + kColumns) % kColumns;
            const float a = spread[std::size_t(k)] * kReach[layer] + 4.f * unit * float(layer);
            const float strength = alpha * (1.f - .2f * float(layer));
            for (int side : {-1, 1}) {
                // Strands are broken here and there, as the template's are.
                const std::uint32_t seed = std::uint32_t(column + 7) * 31u + std::uint32_t(layer);
                const std::uint32_t salt = 0x5e7du + std::uint32_t(side + 1);
                if (hash01(seed, salt) < .6f) continue;
                const float scatter = 14.f * unit * (hash01(seed, salt + 8u) - .5f);
                dot({x + scatter * .6f, y + float(side) * a + scatter}, (3.6f - .3f * float(layer)) * unit,
                    strength * (layer == 0 ? .7f : 1.f));
            }
        }
        for (int side : {-1, 1}) {
            if (h(5 + side) < .25f)
                dot({x + pitch * (h(7) - .5f), y + float(side) * (60.f + 300.f * h(8)) * unit}, 2.4f * unit,
                    alpha * .6f);
        }
    }
}

// Colours swept round the ring and turning slowly. The template's own colours run through red,
// orange, yellow and magenta; a chosen scheme sweeps through its own shades instead.
sk_sp<SkShader> ringSweep(const Palette& colors, bool templateColours, SkPoint center, int tMs, float lift,
                          float alpha) {
    std::vector<SkColor4f> stops;
    if (templateColours) {
        for (std::uint32_t c : {0xff2a34u, 0xff3a24u, 0xff9a34u, 0xff2a6cu, 0xff2ac0u, 0xff2a34u})
            stops.push_back(rgb(c));
    } else {
        stops = {colors.main, colors.tip, mix(colors.main, colors.core, .4f), colors.tip, colors.main};
    }
    for (SkColor4f& c : stops) c = withAlpha(mix(c, rgb(0xffe070), lift), alpha);
    const SkGradient gradient({stops, {}, SkTileMode::kClamp}, SkGradient::Interpolation{});
    const SkMatrix spin = SkMatrix::RotateDeg(float(tMs) / 1000.f * 15.f, center);
    return SkShaders::SweepGradient(center, gradient, &spin);
}

void drawRadialLines(SkCanvas& canvas, const Palette& colors, bool templateColours, int tMs,
                     const std::vector<float>& h, SkPoint center, float radius, float unit, float alpha) {
    // Mirrored left and right: the spectrum runs from the top down both sides.
    const int half = int(h.size());
    const int count = 2 * half;
    SkPathBuilder rays, dots;
    for (int i = 0; i < count; ++i) {
        const float a = -kPi * .5f + (float(i) + .5f) / float(count) * 2.f * kPi;
        const float len = h[std::size_t(i < half ? i : count - 1 - i)];
        rays.moveTo(polar(center, radius, a));
        rays.lineTo(polar(center, radius + len, a));
        // A second spectrum of square dots scattered inwards from the ring.
        const float dot = 7.f * unit;
        for (std::uint32_t k = 0; k < 2; ++k) {
            const std::uint32_t seed = std::uint32_t(i) * 2u + k;
            if (hash01(seed, 0xd07u) < .45f) continue;
            const float depth = .15f + .6f * hash01(seed, 0xd08u);
            const SkPoint at = polar(center, radius - 8.f * unit - depth * len, a + .01f * (hash01(seed, 0xd09u) - .5f));
            dots.addRect(SkRect::MakeXYWH(at.x() - dot * .5f, at.y() - dot * .5f, dot, dot));
        }
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeWidth(5.6f * unit);
    paint.setShader(ringSweep(colors, templateColours, center, tMs, 0.f, alpha));
    canvas.drawPath(rays.detach(), paint);
    paint.setStyle(SkPaint::kFill_Style);
    paint.setShader(ringSweep(colors, templateColours, center, tMs, .65f, alpha));
    canvas.drawPath(dots.detach(), paint);
}

// The HUD of the sixth style: arcs stacked over the top whose lengths follow the bands, tick
// arcs at both sides that fill out with the bass, and a fan of rays below.
void drawHud(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
             float height, float unit, float alpha, float intensity) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setBlendMode(SkBlendMode::kPlus);
    const auto oval = [&](float r) {
        return SkRect::MakeLTRB(center.x() - r, center.y() - r, center.x() + r, center.y() + r);
    };
    // Stacked arcs over the top.
    const std::vector<float> stack = peaked(spectrumRow(frame.bands, 6, intensity, tMs, .2f, 0.f), .08f, 1.f, 1.2f);
    for (int k = 0; k < 6; ++k) {
        const float r = height * (.335f + .02f * float(k));
        const float span = 8.f + 44.f * stack[std::size_t(k)];
        paint.setStrokeCap(SkPaint::kRound_Cap);
        paint.setStrokeWidth(7.f * unit);
        paint.setColor4f(withAlpha(mix(colors.main, colors.tip, float(k) / 5.f), alpha * .95f));
        canvas.drawArc(oval(r), -90.f - span, 2.f * span, false, paint);
    }
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeWidth(4.f * unit);
    const double seconds = double(tMs) / 1000.0;
    const auto swing = [seconds](double rate, std::uint32_t seed) {
        return .5f + .5f * smoothNoise(seconds * rate, seed);
    };
    paint.setColor4f(withAlpha(mix(colors.main, rgb(0x6a5cff), .35f), alpha * .9f));
    const float arcSpan = 55.f + 60.f * swing(.1, 6200u);
    canvas.drawArc(oval(height * .39f), -90.f - arcSpan, 2.f * arcSpan, false, paint);
    paint.setStrokeCap(SkPaint::kButt_Cap);
    // Tick arcs at the sides: a full outer meter, and an inner one that opens wide on loud bass.
    const auto ticks = [&](float r, float length, float span, float spacing, SkColor4f color, float strength) {
        SkPathBuilder marks;
        for (float side : {0.f, 180.f}) {
            for (float d = -span; d <= span + .01f; d += spacing) {
                const float a = (side + d) * kPi / 180.f;
                marks.moveTo(polar(center, r, a));
                marks.lineTo(polar(center, r + length, a));
            }
        }
        strokeHot(canvas, marks.detach(), color, 4.f * unit, alpha * strength, .12f);
    };
    // The outer meter sweeps open and shut slowly; the inner one opens wide on loud bass.
    ticks(height * .555f, 50.f * unit, 15.f + 60.f * swing(.12, 6100u), 1.6f, mix(colors.main, colors.tip, .15f), .95f);
    const float bass = std::clamp(frame.low * intensity, 0.f, 1.f);
    ticks(height * .45f, 26.f * unit, 6.f + 22.f * bass * bass, 1.6f, colors.tip, .85f);
    // A short bright block at the heart of each side meter.
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeWidth(14.f * unit);
    paint.setColor4f(withAlpha(colors.tip, alpha * (.6f + .3f * std::clamp(frame.level * intensity, 0.f, 1.f))));
    for (float side : {0.f, 180.f}) canvas.drawArc(oval(height * .47f), side - 3.5f, 7.f, false, paint);
    // The fan below, mirrored about the vertical.
    constexpr int kFan = 22;
    const std::vector<float> fan = peaked(spectrumRow(frame.bands, kFan, intensity, tMs, .3f, .25f),
                                          45.f * unit, 90.f * unit, 1.3f, .5f);
    SkPathBuilder rays;
    for (int i = -kFan + 1; i < kFan; ++i) {
        const float a = kPi * .5f + float(i) * 1.25f * kPi / 180.f;
        const float len = fan[std::size_t(std::abs(i))];
        rays.moveTo(polar(center, height * .37f, a));
        rays.lineTo(polar(center, height * .37f + len, a));
    }
    SkPaint fanPaint;
    fanPaint.setAntiAlias(true);
    fanPaint.setStyle(SkPaint::kStroke_Style);
    fanPaint.setBlendMode(SkBlendMode::kPlus);
    fanPaint.setStrokeWidth(7.f * unit);
    fanPaint.setColor4f(withAlpha(mix(colors.main, colors.deep, .2f), alpha * .9f));
    canvas.drawPath(rays.detach(), fanPaint);
}
} // namespace

void drawLedEqualizer(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                      float width, float height, float alpha) {
    const VisualizerVariant shape = visualizer.variant;
    const auto colors = palette(visualizer.scheme, shape);
    const float unit = std::min(width, height) / 1080.f;
    const bool radialStyle = radialShape(shape);
    const float baseline = height * .73f;
    const SkPoint center{width * .5f, height * .5f};
    const SkPoint focus = radialStyle || shape == VisualizerVariant::ParticleStream ? center
                                                                                     : SkPoint{width * .5f, baseline};
    const bool dimBase = shape == VisualizerVariant::RadialLines || shape == VisualizerVariant::ParticleStream;
    if (visualizer.background)
        drawBase(canvas, colors, frame, focus, radialStyle, dimBase ? .5f : 1.f, width, height, alpha);
    const float warm = std::clamp(float(tMs - visualizer.startMs) / 20000.f, 0.f, 1.f);
    drawAtmosphere(canvas, colors, frame, tMs, focus, radialStyle, shape == VisualizerVariant::Default, warm,
                   shape == VisualizerVariant::ParticleStream ? .4f : shape == VisualizerVariant::RadialLines ? .55f : 1.f,
                   width, height, unit, alpha);

    const SkMatrix camera = cameraMatrix(tMs, frame, center, unit, .015f, 5.f, .25f);
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.concat(camera);
    // The cover first: it must not hide the spectrum.
    if (visualizer.cover) {
        const SkPoint at = radialStyle || shape == VisualizerVariant::ParticleStream ? center
                                                                                     : SkPoint{width * .5f, height * .4f};
        drawCover(canvas, *visualizer.cover, at, height * (radialStyle ? .26f : .16f), alpha);
    }
    const float progress = progressAt(visualizer, tMs);
    const float intensity = visualizer.intensity;
    const float reach = baseline - height * .03f; // the tallest columns nearly touch the top
    {
        // The filled mountain is already bright, so it glows less.
        const float glow = shape == VisualizerVariant::Mountain ? .3f
                           : shape == VisualizerVariant::Default || shape == VisualizerVariant::RadialLines ||
                                     shape == VisualizerVariant::ParticleStream
                               ? .4f
                           : shape == VisualizerVariant::FineLines ? .55f
                                                                   : .9f;
        BloomLayer bloom(canvas, unit, glow + .3f * frame.pulse, 1.2f, withAlpha(colors.main, .6f));
        switch (shape) {
        case VisualizerVariant::FineLines:
            drawFineLines(canvas, colors,
                          fineLineHeights(frame.bands, intensity, tMs, unit, reach),
                          baseline, width, unit, alpha);
            drawTrack(canvas, colors, baseline, 0, width, progress, visualizer.progress, unit, alpha);
            break;
        case VisualizerVariant::Mountain:
            drawMountain(canvas, colors,
                         peaked(spectrumRow(frame.bands, 64, intensity, tMs, .2f, .45f), 10.f * unit, reach * .85f,
                                2.3f, .7f),
                         tMs, baseline, width, unit, alpha);
            drawTrack(canvas, colors, baseline, 0, width, progress, visualizer.progress, unit, alpha);
            break;
        case VisualizerVariant::ParticleStream:
            drawParticleStream(canvas, colors, frame, tMs, center.y(), width, unit, alpha, intensity);
            if (visualizer.progress) drawHotDot(canvas, {width * progress, center.y()}, 7.f * unit, colors.core, alpha);
            break;
        case VisualizerVariant::RadialLines: {
            const float radius = height * .385f, limit = height * .24f;
            drawRadialLines(canvas, colors, visualizer.scheme == VisualizerScheme::Default, tMs,
                            smoothed(peaked(spectrumRow(frame.bands, 120, intensity, tMs, .2f, .3f), 20.f * unit,
                                            limit, 1.5f, .6f),
                                     5),
                            center, radius, unit, alpha);
            drawTrack(canvas, colors, center.y(), center.x() - radius * .95f, center.x() + radius * .95f, progress,
                      visualizer.progress, unit, alpha * .8f);
            break;
        }
        case VisualizerVariant::RadialSegments:
            drawHud(canvas, colors, frame, tMs, center, height, unit, alpha, intensity);
            drawTrack(canvas, colors, center.y(), center.x() - height * .32f, center.x() + height * .32f, progress,
                      visualizer.progress, unit, alpha * .8f);
            break;
        default:
            drawStripedBars(canvas, colors, peaked(spectrumRow(frame.bands, 16, intensity, tMs, .35f, .3f),
                                                   150.f * unit, reach, 2.f, .8f),
                            baseline, width, height, unit, alpha);
            drawTrack(canvas, colors, baseline, 0, width, progress, visualizer.progress, unit, alpha);
            break;
        }
    }
}

} // namespace subtitle::skia::viz
