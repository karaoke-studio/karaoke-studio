// Preset "audio_tunnel": a new ring leaves the centre at a steady pace and flies past the
// camera. Whatever the music did at that moment stays with the ring: its two arcs are as long,
// and turned as far, as the song was loud. Dots sit on the arcs' ends, every fifth ring burns
// white, and the closer a ring comes the further it falls out of focus. The "hexagon" shape
// sends hexagons instead. "on_beat" sends the rings in time with the song: see beatRings.
// A dark disc (or the cover) covers the vanishing point.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkPathMeasure.h"
#include "include/core/SkRRect.h"
#include "include/effects/SkRuntimeEffect.h"

#include <algorithm>
#include <stdexcept>
#include <vector>

namespace subtitle::skia::viz {
namespace {

// Time between rings, and from the centre to the lens.
struct Pace {
    double emitMs, flightMs;
};
constexpr Pace kCircles{120.0, 3000.0}, kHexagons{200.0, 4000.0};
constexpr float kTravel = 875.f;    // over that flight, towards a camera 1000 away
constexpr float kDisc = 158.f;

struct Palette {
    SkColor4f line, dot, flash, edge, wall, haze, lamp;
};

Palette palette(const AudioVisualizer& visualizer) {
    if (visualizer.scheme == VisualizerScheme::Custom) {
        const auto& [main, accent, ground] = visualizer.custom;
        const SkColor4f white{1, 1, 1, 1}, black{0, 0, 0, 1};
        return {main, mix(accent, white, .3f), mix(main, white, .6f), mix(main, black, .35f), mix(ground, main, .1f), ground, accent};
    }
    Palette colors{{.50f, .19f, .97f, 1}, {.60f, .62f, .95f, 1},      {1, .70f, 1, 1}, {.42f, .17f, .72f, 1},
                   {.12f, .03f, .30f, 1}, {.115f, .040f, .34f, 1}, {.42f, .43f, .95f, 1}};
    float turn = 0.f;
    switch (visualizer.scheme) {
    case VisualizerScheme::Default:
    case VisualizerScheme::Custom: return colors;
    case VisualizerScheme::Gold: turn = 130.f; break;
    case VisualizerScheme::Emerald: turn = -112.f; break;
    case VisualizerScheme::Ruby: turn = 88.f; break;
    case VisualizerScheme::Violet: turn = -28.f; break;
    case VisualizerScheme::Rose: turn = 62.f; break;
    }
    for (SkColor4f* color :
         {&colors.line, &colors.dot, &colors.flash, &colors.edge, &colors.wall, &colors.haze, &colors.lamp})
        *color = turnHue(*color, turn);
    return colors;
}

struct Ring {
    std::int64_t index = 0;
    float scale = 0;   // canvas pixels per pixel of the ring at the centre
    float level = 0;   // loudness when it left
    float seconds = 0; // when it left
    float blur = 0;    // radius of the lens blur where the ring is now
    float burn = 0;    // the ring still being made at the centre lights up when the music is loud
    float middle = 0;  // where its first arc points, in degrees
    float weight = 1;  // on the beat: how much the ring counts among the others
};

// In time with the song, a ring leaves on every beat and a few in between, about as densely as
// in the template. The camera is pushed on by every beat.
constexpr double kShoveMs = 150.0;
double travelled(const VisualizerFeatures& features, double audioMs) {
    double distance = .74 * audioMs;
    for (const VisualizerBeat& beat : features.beats) {
        const double since = audioMs - double(beat.seconds) * 1000.0;
        if (since <= 0.0) break;
        distance += kShoveMs * double(beat.strength) * (beat.bar ? 1.3 : 1.) * (1.0 - std::exp(-since / 100.0));
    }
    return distance;
}

struct Departure {
    double ms = 0;
    float middle = 0, burn = 0, weight = 1;
    int phase = 2; // as the index of a ring in the template: 0 burns, 1 carries the thin lines and a wall
};
// Every departure from `from` to `to`, oldest first. The arcs turn half a circle in a bar, which
// brings them upright again on its first beat: the burning rings stand along four, three or two
// axes, as the song is counted (six in 6/8).
std::vector<Departure> departures(const AudioVisualizer& visualizer, double from, double to) {
    const auto& beats = visualizer.features->beats;
    std::vector<Departure> out;
    if (beats.size() < 2) {
        for (auto k = std::int64_t(std::max(std::ceil(from / kCircles.emitMs), 0.0)); double(k) * kCircles.emitMs <= to; ++k)
            out.push_back({double(k) * kCircles.emitMs, float(k % 40) * 9.f, k % 5 == 0 ? 1.f : 0.f, 1.f, int(k % 5)});
        return out;
    }
    const int division = visualizer.beatDivision, parts = beatsPerBar(*visualizer.features) * division;
    std::vector<float> lengths;
    for (std::size_t i = 1; i < beats.size(); ++i) lengths.push_back(beats[i].seconds - beats[i - 1].seconds);
    std::nth_element(lengths.begin(), lengths.begin() + std::ptrdiff_t(lengths.size() / 2), lengths.end());
    const double usual = std::max(double(lengths[lengths.size() / 2]) * 1000.0, 120.0);
    int share = division; // rings to a beat
    while (usual / double(share) > kCircles.emitMs * 1.42 && share < 24) share *= 2;
    const double step = usual / double(share);
    const auto plain = [&](double ms, float target, int phase) {
        if (ms >= std::max(from, 0.0) && ms <= to) out.push_back({ms, 180.f * target - 90.f, 0.f, .8f, phase});
    };
    // Before the first beat, and after the last, the rings keep the pace.
    const double first = double(beats.front().seconds) * 1000.0;
    for (int k = int(first / step); k >= 1; --k) plain(first - step * k, 1.f - float(k) / float(share * parts / division), 2);
    const auto steps = strikes(*visualizer.features, parts / division, 1, float(to / 1000.0) + 60.f);
    for (std::size_t i = 0; i < steps.size(); ++i) {
        const double at = double(steps[i].seconds) * 1000.0;
        if (at > to) break;
        const bool last = i + 1 >= steps.size();
        const double gap = last ? to + step - at : double(steps[i + 1].seconds) * 1000.0 - at;
        if (at + gap < from) continue;
        const int count = last ? int(gap / step) + 1 : std::max(int(std::lround(gap / step)), 1);
        const float ahead = last ? float(count) / float(share * parts / division) : steps[i + 1].target - steps[i].target;
        if (at >= std::max(from, 0.0))
            out.push_back({at, 180.f * steps[i].target - 90.f, steps[i].bar ? 1.f : .4f + .35f * beats[i].strength,
                           steps[i].bar ? 1.45f : 1.f, 0});
        for (int k = 1; k < count; ++k)
            plain(last ? at + step * k : at + gap * double(k) / double(count),
                  steps[i].target + ahead * float(k) / float(count), steps[i].bar && k == 1 ? 1 : 2);
    }
    return out;
}

// The lens keeps the middle sharp and blurs with the square of the distance from it.
float lensBlur(float radius, float unit) {
    const float r = radius / (960.f * unit);
    return 40.f * unit * std::min(std::pow(r, 1.65f), 1.5f);
}

// A stroke out of focus: a stack of thinner and wider strokes gives a line's profile behind a
// round aperture, at a fraction of what blurring paths this large costs.
void strokeSoft(SkCanvas& canvas, const SkPath& path, SkColor4f color, float width, float blur, float alpha) {
    if (alpha <= .003f) return;
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeJoin(SkPaint::kRound_Join);
    paint.setBlendMode(SkBlendMode::kPlus);
    if (blur < .5f) {
        paint.setStrokeWidth(std::max(width, 1.f));
        paint.setColor4f(withAlpha(color, alpha));
        canvas.drawPath(path, paint);
        return;
    }
    const float wide = width + 2.f * blur, narrow = std::max(std::abs(width - 2.f * blur) * .5f, 1.f);
    const float peak = std::min(1.f, 1.27f * width / (2.f * blur));
    // Not so many that each one is too faint for eight bits to keep its hue.
    const int steps = std::clamp(std::min(int(blur * .7f) + 2, int(alpha * peak / .055f)), 3, 8);
    for (int i = 0; i < steps; ++i) {
        const float t = (float(i) + .5f) / float(steps);
        paint.setStrokeWidth(narrow + (wide - narrow) * t);
        paint.setColor4f(withAlpha(color, alpha * peak / float(steps)));
        canvas.drawPath(path, paint);
    }
}

// The two shapes strokes follow here look the same in every quarter, so the distance to them is
// taken in one quarter: x points at the middle of an arm.
const sk_sp<SkRuntimeEffect>& softShape(bool hexagon) {
    static const auto compile = [](const char* distance) {
        const SkString code = SkStringPrintf(R"(
            uniform float2 center;
            uniform float2 axis;
            uniform float2 end;
            uniform float radius;
            uniform float2 ramp;
            layout(color) uniform half4 color;
            float away(float2 a, float2 b, float2 p) {
                float2 side = b - a;
                return length(p - a - side * saturate(dot(p - a, side) / max(dot(side, side), 1e-4)));
            }
            half4 main(float2 at) {
                float2 d = at - center;
                float2 p = abs(float2(dot(d, axis), d.y * axis.x - d.x * axis.y));
                float off = %s;
                return color * half(saturate((ramp.x - off) * ramp.y));
            }
        )", distance);
        auto result = SkRuntimeEffect::MakeForShader(code);
        if (!result.effect) throw std::runtime_error(result.errorText.c_str());
        return result.effect;
    };
    // `end` is where the arm stops: on the circle, or on the hexagon's sloping or level side.
    static const sk_sp<SkRuntimeEffect> arc =
        compile("p.y * end.x <= p.x * end.y ? abs(length(p) - radius) : length(p - end)");
    static const sk_sp<SkRuntimeEffect> corner = compile(
        "min(away(float2(radius, 0), float2(max(end.x, radius * .5), min(end.y, radius * .8660254)), p),"
        "    end.x < radius * .5 ? away(float2(radius * .5, radius * .8660254), end, p) : 1e6)");
    return hexagon ? corner : arc;
}

// Two opposite arms of a circle (or a hexagon), out of focus, in one pass: a line's profile behind
// a round aperture. `path` only bounds the pixels to visit.
void strokeArms(SkCanvas& canvas, const SkPath& path, SkPoint center, float radius, float middle, SkPoint end,
                bool hexagon, SkColor4f color, float width, float blur, float alpha) {
    if (alpha <= .003f) return;
    if (blur < .5f) {
        strokeSoft(canvas, path, color, width, blur, alpha);
        return;
    }
    const float wide = width + 2.f * blur, narrow = std::max(std::abs(width - 2.f * blur) * .5f, 1.f);
    const float peak = std::min(1.f, 1.27f * width / (2.f * blur));
    SkRuntimeShaderBuilder builder(softShape(hexagon));
    builder.uniform("center") = center;
    builder.uniform("axis") = SkPoint{std::cos(middle * kPi / 180.f), std::sin(middle * kPi / 180.f)};
    builder.uniform("end") = end;
    builder.uniform("radius") = radius;
    builder.uniform("ramp") = SkPoint{wide * .5f, 2.f / std::max(wide - narrow, 1.f)};
    builder.uniform("color") = withAlpha(color, alpha * peak).premul();
    SkPaint paint;
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(builder.makeShader());
    // The shader fades to nothing inside `reach`, so this only matters where a stroke turns: without
    // it the inner side of a corner can leave out the one pixel on its pivot.
    paint.setAntiAlias(true);
    const float reach = wide * .5f + 1.f;
    if (canvas.recordingContext()) {
        // A band between two ovals needs no path rendering on the GPU.
        const float inner = std::max((hexagon ? radius * .8660254f : radius) - reach, 0.f), outer = radius + reach;
        const auto oval = [&](float r) {
            return SkRRect::MakeOval(SkRect::MakeLTRB(center.x() - r, center.y() - r, center.x() + r, center.y() + r));
        };
        if (inner > 1.f) canvas.drawDRRect(oval(outer), oval(inner), paint);
        else canvas.drawRRect(oval(outer), paint);
        return;
    }
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeJoin(SkPaint::kRound_Join);
    paint.setStrokeWidth(2.f * reach);
    canvas.drawPath(path, paint);
}

// A bright dot out of focus is the aperture itself: a soft, evenly lit hexagon.
void drawLens(SkCanvas& canvas, SkPoint at, float radius, float blur, SkColor4f color, float alpha) {
    const float size = radius + .8f * blur;
    const float a = alpha * std::clamp(.8f * radius / size, 0.f, 1.f);
    if (a <= .003f) return;
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setColor4f(withAlpha(color, a));
    if (blur < radius * 1.5f) {
        canvas.drawCircle(at, size, paint);
        return;
    }
    // Softened edges: the same shape again and again, a little smaller each time.
    paint.setColor4f(withAlpha(color, a * .25f));
    for (const float share : {1.16f, 1.04f, .92f, .8f}) {
        SkPathBuilder blades;
        for (int i = 0; i < 6; ++i) {
            const SkPoint corner = polar(at, size * share, (float(i) * 60.f - 90.f) * kPi / 180.f);
            i == 0 ? blades.moveTo(corner) : blades.lineTo(corner);
        }
        canvas.drawPath(blades.close().detach(), paint);
    }
}

void drawBackground(SkCanvas& canvas, const Palette& colors, SkPoint center, float unit, float alpha, float mist) {
    SkPaint paint;
    paint.setColor4f(SkColor4f{.028f, .012f, .06f, alpha});
    canvas.drawPaint(paint);
    paint.setAlphaf(1.f);
    paint.setBlendMode(SkBlendMode::kPlus);
    const SkColor4f haze = colors.haze;
    paint.setShader(radial(center, 1100.f * unit,
                           {withAlpha(haze, alpha * mist), withAlpha(haze, alpha * mist * .77f),
                            withAlpha(haze, alpha * mist * .43f),
                            withAlpha(haze, alpha * mist * .3f), withAlpha(haze, alpha * mist * .15f)},
                           {.15f, .36f, .55f, .78f, 1.f}));
    canvas.drawPaint(paint);
}

// A lamp just out of the picture, shining over everything and brighter with the music.
void drawLamp(SkCanvas& canvas, const Palette& colors, SkPoint center, float height, float unit, float loud,
              float alpha) {
    SkPaint paint;
    paint.setBlendMode(SkBlendMode::kPlus);
    const SkPoint lamp{center.x(), center.y() - height * .5f - 8.f * unit};
    SkMatrix wide = SkMatrix::Translate(lamp.x(), lamp.y());
    wide.preScale(2.6f, 1.f);
    const float shine = alpha * (.35f + .65f * loud);
    paint.setShader(radial({0, 0}, 250.f * unit,
                           {withAlpha(colors.lamp, shine * .95f), withAlpha(colors.lamp, shine * .42f),
                            withAlpha(colors.lamp, shine * .12f), withAlpha(colors.lamp, 0.f)},
                           {0.f, .22f, .55f, 1.f}, &wide));
    canvas.drawPaint(paint);
    SkMatrix core = SkMatrix::Translate(lamp.x(), lamp.y());
    core.preScale(1.9f, 1.f);
    const SkColor4f white{1, 1, 1, 1};
    paint.setShader(radial({0, 0}, 62.f * unit,
                           {withAlpha(white, shine), withAlpha(white, shine * .55f), withAlpha(colors.lamp, 0.f)},
                           {0.f, .3f, 1.f}, &core));
    canvas.drawPaint(paint);
    // Its light in the air, all the way down to the centre.
    paint.setShader(radial({0, 0}, 330.f * unit,
                           {withAlpha(colors.lamp, shine * .16f), withAlpha(colors.lamp, shine * .11f),
                            withAlpha(colors.lamp, 0.f)},
                           {0.f, .5f, 1.f}, &wide));
    canvas.drawPaint(paint);
}

template <class Stroke>
void drawNeonArms(const Palette& colors, const Ring& ring, float burn, float unit, float alpha, const Stroke& stroke) {
    const float age = std::clamp((ring.scale / unit - 1.5f) / 10.5f, 0.f, 1.f);
    // The further it has come, the dimmer and the deeper its colour.
    const SkColor4f deep{colors.line.fR * .7f, colors.line.fG * .65f, colors.line.fB * .97f, 1.f};
    stroke(mix(colors.line, deep, std::min(1.f, age * 2.2f)), 3.f * ring.scale, ring.blur,
               alpha * (.95f - .42f * age));
    if (burn <= 0.f) return;
    // White-hot while sharp, back to the tunnel's own colour once the light is spread out.
    const float spread = std::clamp(ring.blur / (17.f * unit), 0.f, 1.f);
    const float a = alpha * burn * (1.f - .3f * age) * std::clamp(1.f - 3.2f * (age - .38f), .25f, 1.f);
    stroke(mix(colors.flash, mix(colors.line, SkColor4f{1, 1, 1, 1}, .22f), spread), 3.f * ring.scale,
           ring.blur * .9f, a);
    stroke(mix(colors.flash, SkColor4f{1, 1, 1, 1}, .7f), 2.4f * ring.scale, ring.blur * .5f, a * (1.f - spread));
}

SkPath arcs(SkPoint center, float radius, float middle, float sweep) {
    SkPathBuilder path;
    const SkRect oval = SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius,
                                         center.y() + radius);
    for (const float side : {0.f, 180.f}) path.arcTo(oval, middle + side - sweep * .5f, sweep, true);
    return path.detach();
}

// A section of the tunnel ends at this ring: beyond it the wall catches a little light.
void drawWall(SkCanvas& canvas, const Palette& colors, const Ring& ring, SkPoint center, float alpha) {
    const float radius = 110.f * ring.scale;
    SkPaint wall;
    wall.setAntiAlias(true);
    wall.setBlendMode(SkBlendMode::kPlus);
    wall.setShader(radial(center, radius * 1.9f, {withAlpha(colors.wall, alpha * .5f), withAlpha(colors.wall, 0.f)},
                          {.53f, 1.f}));
    SkPathBuilder band;
    band.addCircle(center.x(), center.y(), radius * 1.9f);
    band.addCircle(center.x(), center.y(), radius, SkPathDirection::kCCW);
    canvas.drawPath(band.detach(), wall);
}

void drawCircleRing(SkCanvas& canvas, const Palette& colors, const Ring& ring, float intensity, SkPoint center,
                    float unit, float alpha) {
    const float radius = 110.f * ring.scale;
    const float share = std::clamp((1.02f * ring.level - .13f) * intensity, .015f, .97f); // of half the circle
    const float middle = ring.middle, sweep = share * 180.f;
    const std::int64_t phase = ((ring.index % 5) + 5) % 5;
    const auto stroke = [&](float at, float length, SkColor4f color, float width, float blur, float a) {
        const float half = length * .5f * kPi / 180.f;
        strokeArms(canvas, arcs(center, radius, at, length), center, radius, at,
                   {radius * std::cos(half), radius * std::sin(half)}, false, color, width, blur, a);
    };
    if (phase == 1) {
        // Thin lines in the arcs' gaps.
        const float gap = 180.f - sweep - 9.4f;
        if (gap > 2.f)
            stroke(middle + 90.f, gap, colors.edge, 1.5f * ring.scale, ring.blur, alpha * .7f);
    }
    // The rings of the template all count the same; on the beat, `burn` says how hard each one is hit.
    const bool counted = ring.weight != 1.f || ring.burn > 0.f;
    drawNeonArms(colors, ring, phase == 0 && !counted ? 1.f : ring.burn, unit, alpha * std::min(ring.weight, 1.f),
                 [&](SkColor4f color, float width, float blur, float a) { stroke(middle, sweep, color, width, blur, a); });
    if (ring.weight > 1.f) // the first beat of a bar closes the circle
        stroke(middle + 90.f, 180.f - sweep, mix(colors.line, SkColor4f{1, 1, 1, 1}, .45f), 2.f * ring.scale, ring.blur,
               alpha * .8f);
    for (const float side : {0.f, 180.f})
        for (const float end : {-.5f, .5f})
            drawLens(canvas, polar(center, radius, (middle + side + end * sweep) * kPi / 180.f), 1.35f * ring.scale,
                     ring.blur * .7f, mix(colors.dot, SkColor4f{1, 1, 1, 1}, .3f), alpha);
}

SkPath hexagonPath(SkPoint center, float radius) {
    SkPathBuilder path;
    for (int i = 0; i < 6; ++i) {
        const SkPoint corner = polar(center, radius, float(i) * kPi / 3.f);
        i == 0 ? path.moveTo(corner) : path.lineTo(corner);
    }
    path.close();
    return path.detach();
}

void drawHexagonRing(SkCanvas& canvas, const Palette& colors, const Ring& ring, float intensity, SkPoint center,
                     float unit, float alpha) {
    const float radius = 120.f * ring.scale;
    const SkPath outline = hexagonPath(center, radius);
    SkPathMeasure measure(outline, true);
    const float around = measure.getLength();
    const float reach = std::clamp((.47f * ring.level + .04f) * intensity, .02f, .97f) * .25f * around;
    const std::int64_t phase = ((ring.index % 5) + 5) % 5;
    SkPathBuilder sides;
    SkPoint ends[4] = {};
    for (int side = 0; side < 2; ++side) {
        const float tip = float(side) * .5f * around;
        SkPathBuilder arm;
        if (side == 0) {
            static_cast<void>(measure.getSegment(around - reach, around, &arm, true));
            static_cast<void>(measure.getSegment(0.f, reach, &arm, true));
        } else {
            static_cast<void>(measure.getSegment(tip - reach, tip + reach, &arm, true));
        }
        sides.addPath(arm.detach());
        static_cast<void>(measure.getPosTan(std::fmod(tip - reach + around, around), &ends[side * 2], nullptr));
        static_cast<void>(measure.getPosTan(tip + reach, &ends[side * 2 + 1], nullptr));
    }
    const SkPath path = sides.detach();
    const bool frame = phase == 1 && ring.burn <= 0.f;
    if (frame)
        strokeArms(canvas, outline, center, radius, 0.f, {0.f, radius * .8660254f}, true, colors.edge, 1.5f * ring.scale,
                   ring.blur, alpha * .8f);
    // The arm's end as seen from the centre, in the quarter its corner points into.
    const SkPoint end{std::abs(ends[1].x() - center.x()), std::abs(ends[1].y() - center.y())};
    drawNeonArms(colors, ring, frame ? 1.f : ring.burn, unit, alpha,
                 [&](SkColor4f color, float width, float blur, float a) {
                     strokeArms(canvas, path, center, radius, 0.f, end, true, color, width, blur, a);
                 });
    // Rails of small lights along the corners the arms never reach.
    for (const int corner : {1, 2, 4, 5})
        drawLens(canvas, polar(center, radius, float(corner) * kPi / 3.f), 1.2f * ring.scale, ring.blur * .8f, colors.dot,
                 alpha * .8f);
    for (const SkPoint& end : ends)
        drawLens(canvas, end, 1.35f * ring.scale, ring.blur * .7f, mix(colors.dot, SkColor4f{1, 1, 1, 1}, .3f), alpha);
}
} // namespace

void drawAudioTunnel(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                     float width, float height, float alpha) {
    if (visualizer.variant == VisualizerVariant::Pulse) {
        drawTunnelPulse(canvas, visualizer, frame, tMs, width, height, alpha);
        return;
    }
    const auto colors = palette(visualizer);
    const float unit = std::min(width / 1920.f, height / 1080.f);
    const SkPoint center{width * .5f, height * .5f};
    const bool hexagon = visualizer.variant == VisualizerVariant::Hexagon;
    const bool onBeat = visualizer.variant == VisualizerVariant::OnBeat && frame.features;
    const double now = double(tMs - visualizer.startMs);
    const Rhythm beat = onBeat ? rhythmAt(*frame.features, now) : Rhythm{};
    const float amplitude = frame.features ? amplitudeAt(*frame.features, now) : 0.f;
    const float loud = onBeat ? std::max(.55f * amplitude, beat.punch) : amplitude; // what the lamp follows
    const Stage stage = stageFor(visualizer, center, width, height);
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stage.matrix);
    if (visualizer.background) drawBackground(canvas, colors, center, unit, alpha, hexagon ? .65f : .4f);

    const float beyond = stage.reach(center, std::hypot(width, height) * .5f) + 90.f * unit;
    // Where a flight ends. Usually out of the picture; in a smaller tunnel the rings fade out there.
    const float last = 110.f * 1500.f / (1000.f - kTravel) * unit;
    const auto presence = [&](const Ring& ring) {
        return beyond <= last ? alpha : alpha * std::clamp((last - 110.f * ring.scale) / (.35f * last), 0.f, 1.f);
    };
    std::vector<Ring> rings; // from the centre outwards, the one still being made first
    const Pace pace = hexagon ? kHexagons : kCircles;
    const auto newest = std::int64_t(std::floor(now / pace.emitMs));
    for (int i = -1; !onBeat && i < int(pace.flightMs / pace.emitMs); ++i) {
        Ring ring;
        ring.index = newest - i;
        const double left = i < 0 ? now : double(ring.index) * pace.emitMs;
        if (left < 0.0 && !hexagon) break; // the round tunnel starts empty
        if (i < 0) ring.index = 3, ring.burn = std::clamp((loud - .6f) * 5.f, 0.f, 1.f);
        ring.scale = 1500.f / (1000.f - float((now - left) / pace.flightMs) * kTravel) * unit;
        const float radius = 110.f * ring.scale;
        if (radius > beyond) break;
        ring.level = frame.features ? amplitudeAt(*frame.features, std::max(left, 0.0)) : 0.f;
        ring.seconds = float(left / 1000.0);
        ring.blur = lensBlur(radius, unit);
        if (ring.blur < 1.6f * unit) ring.blur = 0.f;
        ring.middle = std::fmod(68.f + 30.f * ring.seconds + 120.f * (1.3f * ring.level - .278f), 360.f);
        rings.push_back(ring);
    }
    if (onBeat) {
        const double here = travelled(*frame.features, now);
        const auto place = [&](const Departure& left) {
            Ring ring;
            ring.index = left.phase;
            ring.burn = left.burn;
            ring.middle = left.middle;
            ring.weight = left.weight;
            ring.seconds = float(left.ms / 1000.0);
            ring.level = amplitudeAt(*frame.features, left.ms);
            const double flown = std::min((here - travelled(*frame.features, left.ms)) / pace.flightMs, 1.0);
            ring.scale = 1500.f / (1000.f - float(flown) * kTravel) * unit;
            ring.blur = lensBlur(110.f * ring.scale, unit);
            if (ring.blur < 1.6f * unit) ring.blur = 0.f;
            return ring;
        };
        rings.push_back(place({now, 0.f, beat.punch, .7f, 3}));
        auto left = departures(visualizer, now - 2.0 * pace.flightMs, now);
        rings.front().middle = left.empty() ? -90.f : left.back().middle;
        for (auto one = left.rbegin(); one != left.rend(); ++one) {
            const Ring ring = place(*one);
            if (110.f * ring.scale > beyond || here - travelled(*frame.features, one->ms) >= pace.flightMs) break;
            rings.push_back(ring);
        }
    }
    // Outside the bloom: a layer is composited over the picture, and the walls' wide, dark fills
    // would dim what lies behind them there.
    if (visualizer.background && !hexagon)
        for (const Ring& ring : rings)
            if (((ring.index % 5) + 5) % 5 == 1) drawWall(canvas, colors, ring, center, presence(ring));
    {
        BloomLayer bloom(canvas, {{5.f * unit, .5f}, {18.f * unit, .55f}, {70.f * unit, .42f}});
        for (const Ring& ring : rings) {
            if (hexagon) drawHexagonRing(canvas, colors, ring, visualizer.intensity, center, unit, presence(ring));
            else drawCircleRing(canvas, colors, ring, visualizer.intensity, center, unit, presence(ring));
        }
        bloom.finish();
    }
    if (visualizer.background) { // hangs from the top of the frame, wherever the tunnel is
        placed.restore();
        drawLamp(canvas, colors, center, height, unit, loud, alpha);
    }
    SkAutoCanvasRestore placedAgain(&canvas, true);
    if (visualizer.background) canvas.concat(stage.matrix);
    SkPaint disc;
    disc.setAntiAlias(true);
    disc.setColor4f(SkColor4f{.02f, .012f, .035f, alpha});
    const float radius = kDisc * unit * (1.f + .06f * beat.punch - .04f * beat.inhale);
    if (hexagon) canvas.drawPath(hexagonPath(center, 172.f * unit), disc);
    else canvas.drawCircle(center, radius, disc);
    if (visualizer.cover) drawCover(canvas, visualizer, center, hexagon ? 148.f * unit : radius, alpha);
    if (visualizer.progress)
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, (hexagon ? 136.f : 146.f) * unit,
                        withAlpha(colors.dot, .18f), colors.line, unit, alpha);
}

} // namespace subtitle::skia::viz
