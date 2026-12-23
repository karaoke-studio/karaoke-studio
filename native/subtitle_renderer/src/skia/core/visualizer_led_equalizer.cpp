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
    SkColor4f block; // the tumbling blocks and shards
};

Palette palette(const AudioVisualizer& visualizer) {
    const auto make = [](std::uint32_t main, std::uint32_t core, std::uint32_t tip, std::uint32_t deep,
                         std::uint32_t block = 0) {
        return Palette{rgb(main), rgb(core), rgb(tip), rgb(deep), rgb(block ? block : main)};
    };
    const auto scheme_only = [](std::uint32_t main, std::uint32_t core) {
        return Palette{rgb(main), rgb(core), mix(rgb(main), rgb(core), .35f), mix(rgb(main), rgb(0x000000), .82f),
                       rgb(main)};
    };
    switch (visualizer.scheme) {
    case VisualizerScheme::Custom: {
        const auto& [main, accent, ground] = visualizer.custom;
        return {main, mix(accent, SkColor4f{1, 1, 1, 1}, .55f), accent, ground, accent};
    }
    case VisualizerScheme::Gold: return scheme_only(0xffa62a, 0xfff0c0);
    case VisualizerScheme::Emerald: return scheme_only(0x22e6a0, 0xd8fff0);
    case VisualizerScheme::Ruby: return scheme_only(0xff2f45, 0xffd8dc);
    case VisualizerScheme::Violet: return scheme_only(0x9c5cff, 0xeee2ff);
    case VisualizerScheme::Rose: return scheme_only(0xff45c0, 0xffe0f4);
    case VisualizerScheme::Default: break;
    }
    // Each style keeps the colours it has in the template.
    switch (visualizer.variant) {
    case VisualizerVariant::FineLines: return make(0xff14cc, 0xffd8f6, 0xff4ce6, 0x5c0040);
    case VisualizerVariant::Mountain: return make(0xff2408, 0xffeec4, 0xf49ce4, 0x480600, 0xff7a14);
    case VisualizerVariant::ParticleStream: return make(0x24ff20, 0xe8ffc0, 0x9cff40, 0x032002);
    case VisualizerVariant::RadialLines: return make(0xff1414, 0xffd0c8, 0xff3cc8, 0x540000);
    case VisualizerVariant::RadialSegments: return make(0x2a6cff, 0xd8ecff, 0x38a8ff, 0x142052, 0x5078ff);
    default: return make(0x1a86ff, 0xd0f6ff, 0x0cf4ff, 0x141c56, 0x4a6cff);
    }
}

// Every style reads its own stretch of the spectrum, evenly spread in Hz, the way the template's
// layers do. The factors below turn a level (1 = the loudest the stretch gets in the song) into a
// height; they were fitted against the template's own render of the same song.
std::vector<float> scaled(std::vector<float> levels, float scale, float floor, float limit) {
    for (float& v : levels) v = std::clamp(floor + scale * v, floor, limit);
    return levels;
}

// The template's colours drift through the hues; a chosen scheme stays between its own shades.
// `shade` (0..1) places the colour between the scheme's main and core colours.
SkColor4f tone(const Palette& colors, bool templateColours, float hue, float saturation, float shade) {
    return templateColours ? hsv(hue, saturation, 1.f) : mix(colors.main, colors.core, std::clamp(shade, 0.f, 1.f));
}

// A slow swing between 0 and 1.
float swing(int tMs, double rate, std::uint32_t seed) {
    return std::clamp(.5f + .75f * smoothNoise(double(tMs) / 1000.0 * rate, seed), 0.f, 1.f);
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
void drawBase(SkCanvas& canvas, const Palette& colors, float throb, SkPoint focus, bool radialStyle,
              float lift, const SkMatrix& ground, float width, float height, float alpha) {
    SkPaint paint;
    const SkColor4f lit = mix(colors.deep, colors.main, lift * (.05f + .1f * throb));
    if (radialStyle) {
        // Wider than tall: the light fades sooner towards the top and bottom.
        SkMatrix wide = SkMatrix::Scale(1.f, .62f);
        wide.postTranslate(0, focus.y() * .38f);
        paint.setShader(radial(focus, width * .66f,
                               {withAlpha(lit, alpha), withAlpha(mix(colors.deep, rgb(0x000000), .35f), alpha),
                                withAlpha(rgb(0x000000), alpha)},
                               {0.f, .55f, 1.f}, &wide));
    } else {
        const SkAutoCanvasRestore turned(&canvas, true);
        canvas.concat(ground);
        paint.setShader(linear({0, 0}, {0, height},
                               {withAlpha(mix(colors.deep, rgb(0x000000), .72f), alpha), withAlpha(lit, alpha),
                                withAlpha(mix(colors.deep, rgb(0x000000), .4f), alpha)},
                               {0.f, std::clamp(groundHeight(ground, focus) / height, .02f, .98f), 1.f}));
        canvas.drawPaint(paint);
    }
    if (radialStyle) canvas.drawPaint(paint);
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
                    bool radialStyle, bool decor, bool cubes, float warm, float glow, float throb, float width, float height, float unit,
                    float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    // A coloured glow along the baseline or round the ring, gone before the frame edges so a
    // layer over the user's own background stays clear there.
    if (radialStyle) {
        paint.setShader(radial(focus, height * .64f,
                               {withAlpha(colors.main, alpha * .012f),
                                withAlpha(colors.main, alpha * (.02f + .05f * throb)), withAlpha(colors.main, 0.f)},
                               {0.f, .62f, 1.f}));
    } else {
        SkMatrix wide = SkMatrix::Scale(1.f, .42f);
        wide.postTranslate(0, focus.y() * .58f);
        paint.setShader(radial(focus, width * .5f,
                               {withAlpha(colors.main, alpha * glow * (.07f + .12f * throb)),
                                withAlpha(colors.main, alpha * glow * .04f), withAlpha(colors.main, 0.f)},
                               {0.f, .5f, 1.f}, &wide));
    }
    canvas.drawPaint(paint);
    paint.setShader(nullptr);
    if (!decor) return;
    // Translucent blocks tumbling slowly out of focus: cubes in the first style, pyramids'
    // triangular faces in the others. Like the template's, they build up over the first seconds.
    const double seconds = double(tMs) / 1000.0;
    const int blocks = 8 + int(std::lround(18.f * warm));
    for (int index = 0; index < blocks; ++index) {
        const auto h = [index](std::uint32_t salt) { return hash01(std::uint32_t(index), 0x5c0bu ^ salt); };
        const SkPoint at{width * (h(1) + .04f * smoothNoise(seconds * .05, 40u + index)),
                         height * (h(2) + .05f * smoothNoise(seconds * .04, 80u + index))};
        const float size = (32.f + 120.f * h(3) * h(3)) * unit;
        const float turn = h(4) * 360.f + float(seconds) * (6.f + 12.f * h(5)) * (h(6) < .5f ? -1.f : 1.f);
        const float flatten = .35f + .65f * std::abs(std::cos(h(7) * 6.28f + float(seconds) * (.15f + .25f * h(8))));
        const float strength = alpha * (.1f + .12f * h(9)) * (.7f + .5f * frame.level);
        if (cubes) {
            drawCube(canvas, at, size * .8f, turn * kPi / 180.f, h(7) * 6.28f + float(seconds) * (.15f + .25f * h(8)),
                     mix(colors.block, colors.deep, .35f), strength * 1.2f, (1.f + 6.f * h(10)) * unit, unit);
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
        face.setColor4f(withAlpha(mix(colors.block, colors.deep, .3f), strength * 1.35f));
        canvas.drawPath(shape, face);
        face.setStyle(SkPaint::kStroke_Style);
        face.setStrokeWidth(2.f * unit);
        face.setColor4f(withAlpha(colors.block, strength * .3f));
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
        drawShard(canvas, bit, colors.block, colors.block);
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
                     float width, float height, float unit, float alpha, float intensity) {
    const int count = int(h.size());
    const float pitch = width / float(count), gap = 10.f * unit;
    // Low bars get finer stripes, or they would only ever be two or three high.
    const float fine = std::clamp(1.7f * intensity, .34f, 1.f);
    const float stripe = 10.6f * unit * fine, step = 18.f * unit * fine;
    SkPathBuilder lit, held, columns;
    for (int i = 0; i < count; ++i) {
        const float x0 = float(i) * pitch + gap * .5f, x1 = float(i + 1) * pitch - gap * .5f;
        const int rows = std::max(int(h[std::size_t(i)] / step), 1);
        for (int row = 0; row < rows + 2; ++row) {
            const float y = baseline - 3.f * unit * fine - float(row) * step;
            if (y - stripe < 0) break;
            // Dim stripes at the foot of every bar and two more over its top.
            (row >= 2 && row < rows ? lit : held).addRect(SkRect::MakeLTRB(x0, y - stripe, x1, y));
        }
        // Light between the stripes keeps each bar a solid column.
        const float top = std::max(baseline - 3.f * unit * fine - float(rows) * step, 0.f);
        columns.addRect(SkRect::MakeLTRB(x0, top, x1, baseline));
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setColor4f(withAlpha(colors.main, alpha * .3f));
    canvas.drawPath(columns.detach(), paint);
    paint.setAlphaf(1.f); // the paint alpha would dim the gradient below as well
    // Cyan, a little bluer at the foot.
    paint.setShader(linear({0, baseline}, {0, baseline - height * .45f},
                           {withAlpha(mix(colors.main, colors.tip, .85f), alpha * .95f), withAlpha(colors.tip, alpha)},
                           {0.f, 1.f}));
    canvas.drawPath(lit.detach(), paint);
    paint.setShader(nullptr);
    paint.setColor4f(withAlpha(mix(colors.main, colors.deep, .25f), alpha * .75f));
    canvas.drawPath(held.detach(), paint);
}

void drawFineLines(SkCanvas& canvas, const Palette& colors, bool templateColours, int tMs, const std::vector<float>& h,
                   float baseline, float width, float unit, float alpha) {
    const int count = int(h.size());
    // The glow of the template: a wash of colour under the loud stretches of lines.
    drawRowGlow(canvas, h, baseline, width, mix(colors.main, rgb(0xff1a50), .2f), unit, alpha * .95f);
    SkPathBuilder lines;
    for (int i = 0; i < count; ++i) {
        const float x = (float(i) + .5f) * width / float(count);
        lines.moveTo(x, baseline);
        lines.lineTo(x, baseline - h[std::size_t(i)]);
    }
    // Magenta, turning towards pink at both ends now and then.
    const SkColor4f middle = tone(colors, templateColours, 300.f, .6f, .35f);
    const SkColor4f ends = tone(colors, templateColours, 302.f + 24.f * swing(tMs, .17, 6300u), .6f, .15f);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeWidth(5.4f * unit);
    paint.setShader(linear({0, 0}, {width, 0},
                           {withAlpha(ends, alpha), withAlpha(middle, alpha), withAlpha(middle, alpha), withAlpha(ends, alpha)},
                           {0.f, .35f, .65f, 1.f}));
    canvas.drawPath(lines.detach(), paint);
}

void drawMountain(SkCanvas& canvas, const Palette& colors, bool templateColours, const std::vector<float>& h, int tMs,
                  float baseline, float width, float unit, float alpha) {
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
    drawRowGlow(canvas, h, baseline, width, colors.main, unit, alpha * 1.1f);
    SkPaint fill;
    fill.setAntiAlias(true);
    const float seconds = float(tMs) / 1000.f;
    // Pastels mirrored about the middle: yellow at the ends through peach to lilac in the centre.
    // Every few seconds the warm end washes over the whole row.
    const float wash = std::pow(.5f + .5f * std::cos((seconds - 11.3f) * 2.f * kPi / 6.f), 9.f);
    const float centreHue = -58.f + 80.f * wash;
    const auto pastel = [&](float x) {
        const float hue = std::clamp(centreHue + 215.f * std::max(std::abs(x - .5f) - .04f, 0.f), -58.f, 62.f);
        return withAlpha(tone(colors, templateColours, hue, .37f, .45f + .5f * std::abs(x - .5f)), alpha * .95f);
    };
    fill.setShader(linear({0, 0}, {width, 0},
                          {pastel(0.f), pastel(.125f), pastel(.25f), pastel(.375f), pastel(.5f), pastel(.625f),
                           pastel(.75f), pastel(.875f), pastel(1.f)},
                          {0.f, .125f, .25f, .375f, .5f, .625f, .75f, .875f, 1.f}));
    canvas.drawPath(body, fill);
    strokeHot(canvas, top, colors.core, 1.4f * unit, alpha * .25f, .2f);
}

void drawParticleStream(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, float y,
                        float width, float unit, float alpha, float intensity) {
    // Two slim bands either side of a dark lane, and a hairline through the middle.
    SkPaint band;
    band.setAntiAlias(true);
    band.setBlendMode(SkBlendMode::kPlus);
    band.setColor4f(withAlpha(colors.main, alpha * (.1f + .03f * frame.level)));
    band.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, 1.5f * unit));
    const float edge = 8.f * unit + 44.f * unit * std::clamp(1.4f * intensity, .3f, 1.f);
    canvas.drawRect(SkRect::MakeLTRB(-10.f * unit, y - edge, width + 10.f * unit, y - 8.f * unit), band);
    canvas.drawRect(SkRect::MakeLTRB(-10.f * unit, y + 8.f * unit, width + 10.f * unit, y + edge), band);
    SkPathBuilder rail;
    rail.moveTo(0, y);
    rail.lineTo(width, y);
    strokeHot(canvas, rail.detach(), colors.main, 1.2f * unit, alpha * .6f, .4f);
    // One dot above and one below the lane for each of a hundred bands from 10 to 800 Hz, so notes
    // throw strands of dots outwards.
    constexpr int kDots = 100;
    const std::vector<float> spread =
        scaled(linearRow(frame, 10.f, 800.f, kDots), .6f * 1080.f * unit * intensity, 0.f, .46f * 1080.f * unit);
    // The dots stay coloured to the middle; a hot white core would read as stars.
    SkPaint dotPaint;
    dotPaint.setAntiAlias(true);
    dotPaint.setBlendMode(SkBlendMode::kPlus);
    const auto dot = [&](SkPoint at, float r, float strength) {
        dotPaint.setShader(radial(at, r * 2.4f,
                                  {withAlpha(colors.tip, strength * .45f), withAlpha(colors.tip, 0.f)}, {0.f, 1.f}));
        canvas.drawCircle(at, r * 2.4f, dotPaint);
        dotPaint.setShader(nullptr);
        dotPaint.setColor4f(withAlpha(mix(colors.tip, colors.core, .3f), std::min(strength * 1.5f, 1.f)));
        canvas.drawCircle(at, r, dotPaint);
    };
    for (int i = 0; i < kDots; ++i) {
        const float x = (float(i) + .5f) * width / float(kDots), a = spread[std::size_t(i)];
        for (float side : {-1.f, 1.f}) {
            dot({x, y + side * (a + 5.f * unit)}, 4.4f * unit, alpha);
        }
    }
}

// The template's ring colours, mirrored left and right: warm at the top and the bottom, towards
// magenta at the sides, the whole range drifting between yellow and purple.
sk_sp<SkShader> ringSweep(const Palette& colors, bool templateColours, SkPoint center, float shift, float reach,
                          float alpha) {
    const float base = shift;
    std::vector<SkColor4f> stops;
    constexpr int kStops = 16;
    for (int i = 0; i <= kStops; ++i) {
        // The sweep starts at three o'clock; |cos| is 1 at the sides and 0 at the top and bottom.
        const float a = float(i) / float(kStops) * 2.f * kPi;
        const float upright = 1.f - std::acos(std::min(std::abs(std::sin(a)), 1.f)) / (kPi * .5f);
        stops.push_back(withAlpha(tone(colors, templateColours, std::clamp(base + reach * upright, -62.f, 58.f), .95f,
                                       .5f * upright),
                                  alpha));
    }
    const SkGradient gradient({stops, {}, SkTileMode::kClamp}, SkGradient::Interpolation{});
    return SkShaders::SweepGradient(center, gradient, nullptr);
}

void drawRadialLines(SkCanvas& canvas, const Palette& colors, bool templateColours, int tMs,
                     const VisualizerFrame& frame, SkPoint center, float height, float radius, float unit, float alpha,
                     float intensity) {
    // Mirrored left and right, the lowest band at the bottom and the highest at the top: the bass
    // (30 to 100 Hz) as thick lines standing outwards, the mids (220 to 1280 Hz) as dots inside.
    constexpr int kHalf = 150, kDots = 110;
    const std::vector<float> outer =
        scaled(linearRow(frame, 30.f, 100.f, kHalf), .18f * height * intensity, .016f * height, .17f * height);
    const std::vector<float> inner =
        scaled(linearRow(frame, 220.f, 1280.f, kDots), .3f * height * intensity, 0.f, radius * .75f);
    SkPathBuilder rays, dots;
    for (float side : {-1.f, 1.f}) {
        for (int i = 0; i < kHalf; ++i) {
            const float a = kPi * .5f + side * (float(i) + .5f) / float(kHalf) * kPi;
            rays.moveTo(polar(center, radius, a));
            rays.lineTo(polar(center, radius + outer[std::size_t(i)], a));
        }
        for (int i = 0; i < kDots; ++i) {
            const float a = kPi * .5f + side * (float(i) + .5f) / float(kDots) * kPi;
            const SkPoint at = polar(center, radius - 10.f * unit - inner[std::size_t(i)], a);
            dots.addCircle(at.x(), at.y(), 5.f * unit);
        }
    }
    const float shift = -62.f + 36.f * swing(tMs, .33, 6400u);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeWidth(5.2f * unit);
    paint.setShader(ringSweep(colors, templateColours, center, shift, 62.f, alpha * .95f));
    canvas.drawPath(rays.detach(), paint);
    paint.setStyle(SkPaint::kFill_Style);
    paint.setShader(ringSweep(colors, templateColours, center, shift + 34.f, 66.f, alpha));
    canvas.drawPath(dots.detach(), paint);
}

// A thick arc with round ends, cut into spokes: `spokes` collects them, each trimmed where the
// round end narrows. All angles are in degrees.
void addHatchedArc(SkPathBuilder& spokes, SkPoint center, float r, float thickness, float middle, float halfSpan,
                   float pitch) {
    const float cap = thickness * .5f / r * 180.f / kPi;
    const int reach = int((halfSpan + cap) / pitch);
    for (int i = -reach; i <= reach; ++i) {
        const float past = std::max(std::abs(float(i) * pitch) - halfSpan, 0.f) / cap;
        const float half = thickness * .5f * std::sqrt(std::max(1.f - past * past, 0.f));
        if (half < thickness * .04f) continue;
        const float a = (middle + float(i) * pitch) * kPi / 180.f;
        spokes.moveTo(polar(center, r - half, a));
        spokes.lineTo(polar(center, r + half, a));
    }
}

// The HUD of the sixth style: twelve thin arcs stacked over the top (450 to 1500 Hz, the lowest
// innermost), three hatched arcs at each side (the bass outermost) and a hatched fan below that
// opens with the kick.
void drawHud(SkCanvas& canvas, const Palette& colors, bool templateColours, const VisualizerFrame& frame, int tMs,
             SkPoint center, float height, float unit, float alpha, float intensity) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeWidth(7.2f * unit);
    constexpr int kArcs = 12;
    const std::vector<float> stack = scaled(linearRow(frame, 450.f, 1500.f, kArcs), 180.f * intensity, 5.f, 150.f);
    const float hue = 211.f + 48.f * swing(tMs, .3, 6500u);
    for (int k = 0; k < kArcs; ++k) {
        const float r = height * (.331f + .01014f * float(k)), t = float(k) / float(kArcs - 1);
        paint.setColor4f(withAlpha(tone(colors, templateColours, hue - 36.f * t, .86f, .5f * t), alpha * .95f));
        canvas.drawArc(SkRect::MakeLTRB(center.x() - r, center.y() - r, center.x() + r, center.y() + r),
                       -90.f - stack[std::size_t(k)], 2.f * stack[std::size_t(k)], false, paint);
    }
    paint.setStrokeCap(SkPaint::kButt_Cap);
    const auto draw = [&](SkPathBuilder& spokes, float r, float pitch, float weight, SkColor4f color) {
        paint.setStrokeWidth(r * pitch * kPi / 180.f * weight);
        paint.setColor4f(withAlpha(color, alpha * .95f));
        canvas.drawPath(spokes.detach(), paint);
    };
    const float sideHue = 179.f + 16.f * swing(tMs, .2, 6600u);
    constexpr std::array<float, 3> kHz{400.f, 240.f, 80.f}, kRadius{.511f, .557f, .602f}, kWidest{40.f, 42.f, 52.f};
    for (std::size_t k = 0; k < kHz.size(); ++k) {
        // Every arc is scaled by its own band, or the bass would keep the inner two shut.
        const float level = linearRow(frame, kHz[k], kHz[k], 1, 12.f).front();
        const float span = std::clamp(3.f + (kWidest[k] + 14.f) * level * intensity, 3.f, kWidest[k]);
        SkPathBuilder spokes;
        for (float side : {0.f, 180.f}) addHatchedArc(spokes, center, height * kRadius[k], 37.f * unit, side, span, .89f);
        draw(spokes, height * kRadius[k], .89f, .62f, tone(colors, templateColours, sideHue + 16.f * float(k), .78f,
                                                      .6f - .25f * float(k)));
    }
    const float kick = linearRow(frame, 50.f, 50.f, 1, 8.f).front();
    SkPathBuilder fan;
    addHatchedArc(fan, center, height * .4045f, .112f * height, 90.f, std::clamp(2.f + 38.f * kick * intensity, 2.f, 46.f),
                  2.44f);
    draw(fan, height * .4045f, 2.44f, .42f, tone(colors, templateColours, 215.f, .87f, 0.f));
}
} // namespace

void drawLedEqualizer(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                      float width, float height, float alpha) {
    if (visualizer.variant == VisualizerVariant::Pulse) {
        drawRidgePulse(canvas, visualizer, frame, tMs, width, height, alpha);
        return;
    }
    const VisualizerVariant shape = visualizer.variant;
    const auto colors = palette(visualizer);
    const float unit = std::min(width, height) / 1080.f;
    const bool radialStyle = radialShape(shape);
    const bool templateColours = visualizer.scheme == VisualizerScheme::Default;
    const float baseline = height * .73f;
    const SkPoint center{width * .5f, height * .5f};
    const SkPoint focus = radialStyle || shape == VisualizerVariant::ParticleStream ? center
                                                                                     : SkPoint{width * .5f, baseline};
    const Stage stage = stageFor(visualizer, focus, width, height);
    const bool dimBase = shape == VisualizerVariant::RadialLines || shape == VisualizerVariant::ParticleStream;
    // The stage light swells with the 130 to 150 Hz band, as the template's does.
    const float throb = std::min(linearRow(frame, 140.f, 140.f, 1, 20.f).front(), 1.2f);
    if (visualizer.background)
        drawBase(canvas, colors, throb, stage.map(focus), radialStyle, dimBase ? .4f : 1.f,
                 groundMatrix(visualizer, width, height), width, height, alpha);
    const float warm = std::clamp(float(tMs - visualizer.startMs) / 20000.f, 0.f, 1.f);
    drawAtmosphere(canvas, colors, frame, tMs, stage.map(focus), radialStyle, visualizer.decor,
                   shape == VisualizerVariant::Default, warm,
                   shape == VisualizerVariant::ParticleStream ? .4f : shape == VisualizerVariant::RadialLines ? .55f : 1.f,
                   throb, width, height, unit, alpha);

    const bool still = !visualizer.decor && !radialStyle;
    const SkMatrix camera = still ? SkMatrix() : cameraMatrix(tMs, frame, center, unit, .015f, 5.f, .25f);
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.concat(stage.matrix);
    canvas.concat(camera);
    // The cover first: it must not hide the spectrum.
    if (visualizer.cover) {
        const SkPoint at = radialStyle || shape == VisualizerVariant::ParticleStream ? center
                                                                                     : SkPoint{width * .5f, height * .4f};
        drawCover(canvas, visualizer, at, height * (radialStyle ? .26f : .16f), alpha);
    }
    // The playing dot travels along the spectrum, from left to right even if that is mirrored.
    const float progress = visualizer.mirror ? 1.f - progressAt(visualizer, tMs) : progressAt(visualizer, tMs);
    const float intensity = visualizer.intensity;
    {
        // The filled mountain is already bright, so it glows less.
        const float glow = shape == VisualizerVariant::Mountain || shape == VisualizerVariant::RadialSegments ? .12f
                           : shape == VisualizerVariant::Default || shape == VisualizerVariant::RadialLines ||
                                     shape == VisualizerVariant::ParticleStream
                               ? .4f
                           : .55f;
        BloomLayer bloom(canvas, unit, glow + .3f * frame.pulse, 1.2f, withAlpha(colors.main, .6f));
        switch (shape) {
        case VisualizerVariant::FineLines:
            drawFineLines(canvas, colors, templateColours, tMs,
                          scaled(linearRow(frame, 130.f, 350.f, 150), .88f * height * intensity, 3.f * unit, baseline * 1.05f),
                          baseline, width, unit, alpha);
            drawTrack(canvas, colors, baseline, 0, width, progress, visualizer.progress, unit, alpha);
            break;
        case VisualizerVariant::Mountain:
            drawMountain(canvas, colors, templateColours,
                         scaled(linearRow(frame, 130.f, 350.f, 160), .8f * height * intensity, 4.f * unit, baseline * 1.05f),
                         tMs, baseline, width, unit, alpha);
            drawTrack(canvas, colors, baseline, 0, width, progress, visualizer.progress, unit, alpha);
            break;
        case VisualizerVariant::ParticleStream:
            drawParticleStream(canvas, colors, frame, tMs, center.y(), width, unit, alpha, intensity);
            if (visualizer.progress) drawHotDot(canvas, {width * progress, center.y()}, 7.f * unit, colors.core, alpha);
            break;
        case VisualizerVariant::RadialLines: {
            const float radius = height * .397f;
            drawRadialLines(canvas, colors, templateColours, tMs, frame, center, height, radius, unit, alpha, intensity);
            drawTrack(canvas, colors, center.y(), center.x() - radius * .95f, center.x() + radius * .95f, progress,
                      visualizer.progress, unit, alpha * .8f);
            break;
        }
        case VisualizerVariant::RadialSegments:
            drawHud(canvas, colors, templateColours, frame, tMs, center, height, unit, alpha, intensity);
            drawTrack(canvas, colors, center.y(), center.x() - height * .32f, center.x() + height * .32f, progress,
                      visualizer.progress, unit, alpha * .8f);
            break;
        default:
            drawStripedBars(canvas, colors,
                            scaled(linearRow(frame, 100.f, 350.f, 16, 10.f), .7f * height * intensity, .06f * height * std::min(intensity, 1.f),
                                   baseline * 1.05f),
                            baseline, width, height, unit, alpha, intensity);
            drawTrack(canvas, colors, baseline, 0, width, progress, visualizer.progress, unit, alpha);
            break;
        }
    }
}

} // namespace subtitle::skia::viz
