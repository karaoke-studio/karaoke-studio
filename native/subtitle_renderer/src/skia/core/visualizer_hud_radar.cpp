// Preset "hud_radar": rings of spectra stacked in depth and turning at their own speeds (teal
// bars, red dots and jagged lines), fine waves spreading from the centre, wedges and sparks
// thrown outwards, and two small copies of the dial at the sides over a grid of dots and
// crosses. The "sweep" shape adds a radar beam lighting up contacts as it passes.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"
#include "include/effects/SkImageFilters.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

struct Palette {
    SkColor4f bgTop, bgBottom;
    SkColor4f main[3], accent[3]; // from the top of the dial to its bottom
    SkColor4f waveNear, waveFar;
    SkColor4f young, old, spark;
};

Palette palette(const AudioVisualizer& visualizer) {
    if (visualizer.scheme == VisualizerScheme::Custom) {
        const auto& [main, accent, ground] = visualizer.custom;
        const SkColor4f white{1, 1, 1, 1}, black{0, 0, 0, 1};
        return {ground, mix(ground, black, .7f), {mix(main, white, .15f), main, mix(main, black, .2f)},
                {mix(accent, white, .15f), accent, mix(accent, black, .15f)}, main, mix(main, black, .45f),
                mix(main, white, .35f), accent, mix(accent, white, .5f)};
    }
    Palette colors{rgb(0x1f2236),
                   rgb(0x020d1c),
                   {rgb(0x5cf5bc), rgb(0x55f0dc), rgb(0x4fa9dc)},
                   {rgb(0xf0603c), rgb(0xee2a58), rgb(0xe024b8)},
                   rgb(0x46dc82),
                   rgb(0x1d6f8e),
                   rgb(0x86ffbc),
                   rgb(0xd2589e),
                   rgb(0xf5c98c)};
    float main = 0.f, accent = 0.f;
    switch (visualizer.scheme) {
    case VisualizerScheme::Default:
    case VisualizerScheme::Custom: return colors;
    case VisualizerScheme::Gold: main = -128.f, accent = -145.f; break;
    case VisualizerScheme::Emerald: main = -18.f, accent = 55.f; break;
    case VisualizerScheme::Ruby: main = -172.f, accent = -168.f; break;
    case VisualizerScheme::Violet: main = 88.f, accent = -178.f; break;
    case VisualizerScheme::Rose: main = 158.f, accent = -152.f; break;
    }
    for (SkColor4f* color : {&colors.waveNear, &colors.waveFar, &colors.young, &colors.main[0], &colors.main[1],
                             &colors.main[2]})
        *color = turnHue(*color, main);
    const SkColor4f& tone = colors.main[1];
    colors.bgTop = {.07f + .08f * tone.fR, .07f + .08f * tone.fG, .07f + .08f * tone.fB, 1.f};
    colors.bgBottom = {.01f + .05f * tone.fR, .01f + .05f * tone.fG, .01f + .05f * tone.fB, 1.f};
    for (SkColor4f* color : {&colors.old, &colors.accent[0], &colors.accent[1], &colors.accent[2]})
        *color = turnHue(*color, accent);
    return colors;
}

void drawBackground(SkCanvas& canvas, const Palette& colors, SkPoint center, float width, float height, float unit,
                    float alpha) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setShader(linear({width * .43f, 0}, {width * .5f, height},
                           {withAlpha(colors.bgTop, alpha), withAlpha(colors.bgBottom, alpha)}, {0.f, 1.f}));
    canvas.drawPaint(paint);
    // One lattice: soft dots out at the sides, crosses around the dial.
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(nullptr);
    const float step = 87.6f * unit;
    const int left = int(center.x() / step) + 1, right = int((width - center.x()) / step) + 1;
    const int above = int(center.y() / step) + 1, below = int((height - center.y()) / step) + 1;
    SkPathBuilder crosses;
    for (int row = -above; row < below; ++row) {
        for (int column = -left; column < right; ++column) {
            const SkPoint at{center.x() + (float(column) + .5f) * step, center.y() + (float(row) + .5f) * step};
            const float away = SkPoint::Distance(at, center) / unit;
            const float side = std::clamp((away - 480.f) / 260.f, 0.f, 1.f);
            if (side > 0.f) {
                paint.setColor4f(withAlpha(colors.main[1], alpha * .04f * side));
                canvas.drawCircle(at, 6.f * unit, paint);
            }
            if (away < 760.f) {
                crosses.moveTo(at.x() - 5.f * unit, at.y()).lineTo(at.x() + 5.f * unit, at.y());
                crosses.moveTo(at.x(), at.y() - 5.f * unit).lineTo(at.x(), at.y() + 5.f * unit);
            }
        }
    }
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeWidth(1.f * unit);
    paint.setAlphaf(1.f);
    paint.setShader(radial(center, 760.f * unit,
                           {SkColor4f{.8f, .95f, .9f, .4f * alpha}, SkColor4f{.8f, .8f, .9f, .2f * alpha},
                            SkColor4f{.8f, .8f, .9f, 0.f}},
                           {0.f, .6f, 1.f}));
    canvas.drawPath(crosses.detach(), paint);
}

// Loudness sits high most of the time in a dense mix; this spreads the part that moves over 0..1.
float swing(float loudness) { return std::clamp((loudness - .75f) * 4.f, 0.f, 1.f); }

// The hue swings by `kHueSwing` along half a ring and back along the other half. It is the
// loudest band that wears the ring's own colour, so the colours wander with the melody.
constexpr float kHueSwing = 56.f, kAccentSwing = 68.f;

float fold(float t) { return 1.f - std::abs(2.f * t - 1.f); }

float loudestBand(const VisualizerFrame& frame) {
    if (!frame.features) return 0.f;
    constexpr int kBands = 96;
    const auto row = snapRow(frame, 250.f, 1000.f, kBands);
    const auto top = std::max_element(row.begin(), row.end());
    return row.empty() || *top <= 0.f ? 0.f : float(top - row.begin()) / float(kBands - 1);
}

struct Dial {
    SkPoint center;
    float scale;  // canvas pixels per pixel of the 1920x1080 layout
    float alpha;
    bool full;    // the centre one; the side ones do without the waves' fine rings
};

// Everything concentric. `seconds` turns the rings.
void drawDial(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, const AudioVisualizer& visualizer,
              float seconds, const Dial& dial) {
    using Style = SpectrumRing::Style;
    const SkPoint center = dial.center;
    const float s = dial.scale, alpha = dial.alpha;
    const float grow[2] = {.965f + .08f * swing(frame.low), 1.2f + .3f * swing(frame.high)}; // rings swell with the bass or treble

    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    const float mist = alpha * (dial.full ? 1.f : .45f);
    // A haze of slow, wide waves behind it all.
    paint.setShader(radial(center, 640.f * s,
                           {withAlpha(colors.main[0], mist * .06f), withAlpha(colors.main[0], mist * .08f),
                            withAlpha(colors.main[0], mist * .2f), withAlpha(colors.main[1], mist * .11f),
                            withAlpha(colors.main[2], mist * .05f), withAlpha(colors.main[2], 0.f)},
                           {0.f, .22f, .36f, .54f, .76f, 1.f}));
    canvas.drawCircle(center, 640.f * s, paint);
    // Fine waves running out from the centre.
    paint.setShader(radial({center.x() - 8.f * s, center.y() - 4.f * s}, 200.f * s,
                           {withAlpha(colors.waveNear, alpha * .62f), withAlpha(mix(colors.waveNear, colors.waveFar, .35f), alpha * .32f),
                            withAlpha(colors.waveFar, alpha * .1f), withAlpha(colors.waveFar, 0.f)},
                           {0.f, .36f, .68f, 1.f}));
    canvas.drawCircle(center, 200.f * s, paint);
    if (dial.full) {
        paint.setStyle(SkPaint::kStroke_Style);
        constexpr float kSpacing = 6.7f;
        const float shift = std::fmod(seconds * 1.4f, 1.f);
        for (int i = 0; i < 29; ++i) {
            const float r = (float(i) + shift) * kSpacing, along = r / 195.f;
            paint.setShader(linear({center.x() - 150.f * s, center.y() - 100.f * s},
                                   {center.x() + 150.f * s, center.y() + 120.f * s},
                                   {withAlpha(colors.waveNear, alpha * .5f * (1.f - along)),
                                    withAlpha(mix(colors.waveNear, colors.waveFar, .8f), alpha * .55f * (1.f - along))},
                                   {0.f, 1.f}));
            paint.setStrokeWidth(2.4f * s);
            canvas.drawCircle(center, r * s, paint);
        }
    }

    struct Layer {
        float radius; // on screen at rest
        int bands;
        float height; // nominal, as the spectrum's maximum
        float depth;  // how much the perspective magnifies the layer
        Style style;
        float width;
        int group;    // 0 follows the bass, 1 the treble
        float from, turn; // degrees, and degrees per second
        bool accent;
        float strength;
    };
    const Layer layers[] = {
        {139.f, 40, 625, 1.25f, Style::Line, 2.2f, 1, 306.f, -75.f, false, .8f},
        {194.f, 300, 1250, 1.18f, Style::Dots, 4.2f, 1, 134.f, 50.f, true, 1.f},
        {295.f, 250, 1250, 1.12f, Style::Bars, 2.4f, 0, 0.f, -45.f, false, 1.f},
        {345.f, 600, 1250, 1.07f, Style::Dots, 3.8f, 1, 134.f, 55.f, true, 1.f},
        {402.f, 150, 625, 1.02f, Style::Line, 3.f, 1, 306.f, -65.f, true, .68f},
        {450.f, 360, 1250, .98f, Style::Bars, 2.4f, 0, 0.f, 40.f, false, 1.f},
    };
    const float loudest = loudestBand(frame);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setStrokeJoin(SkPaint::kMiter_Join);
    for (const Layer& layer : layers) {
        const float swell = grow[layer.group];
        SpectrumRing ring{250, 1000, layer.bands, layer.radius * swell * s,
                          layer.height * .1145f * layer.depth * swell * s * visualizer.intensity, layer.style, true, true};
        if (!dial.full) ring.count = layer.style == Style::Line ? layer.bands : layer.bands / 3;
        ring.start += std::fmod(layer.from + seconds * layer.turn, 360.f) * kPi / 180.f;
        const SkPath path = spectrumRing(frame, ring, center);
        const SkColor4f tint = layer.accent ? turnHue(colors.accent[1], -2.f) : turnHue(colors.main[1], 6.f);
        const float hueSwing = layer.accent ? kAccentSwing : kHueSwing;
        constexpr int kStops = 13;
        const float opacity = alpha * std::min(layer.strength * (dial.full ? 1.f : layer.accent ? .6f : 1.5f), 1.f);
        std::vector<SkColor4f> stops;
        std::vector<float> positions;
        for (int i = 0; i < kStops; ++i) {
            const float t = float(i) / float(kStops - 1);
            positions.push_back(t);
            stops.push_back(withAlpha(turnHue(tint, hueSwing * (fold(t) - fold(loudest))), opacity));
        }
        const SkMatrix turned = SkMatrix::RotateDeg(ring.start * 180.f / kPi, center);
        paint.setShader(SkShaders::SweepGradient(
            center, SkGradient({stops, positions, SkTileMode::kClamp}, SkGradient::Interpolation{}), &turned));
        paint.setStrokeWidth(std::max(layer.width * (dial.full ? 1.f : 2.f) * s, .7f));
        canvas.drawPath(path, paint);
        if (!dial.full || layer.style == Style::Bars) continue;
        // The faint second layer just in front, a touch larger.
        SkAutoCanvasRestore restore(&canvas, true);
        canvas.translate(center.x(), center.y());
        canvas.scale(1.013f, 1.013f);
        canvas.translate(-center.x(), -center.y());
        paint.setAlphaf(.24f);
        canvas.drawPath(path, paint);
        paint.setAlphaf(1.f);
    }
}

// Wedges thrown from the centre, blunt end first behind and the point leading, plus small sparks.
void drawBurst(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, const Dial& dial) {
    const SkPoint center = dial.center;
    const float s = dial.scale;
    const double clock = motionClock(tMs, frame, .8f);
    const float drive = .7f + .45f * swing(frame.high);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    const auto colorAt = [&](float age) {
        const SkColor4f pale = mix(colors.young, SkColor4f{1, .97f, .92f, 1}, .72f);
        return age < .6f ? mix(colors.young, pale, std::max(age - .25f, 0.f) / .35f)
                         : mix(pale, colors.old, std::min((age - .6f) / .25f, 1.f));
    };
    forEachParticle(dial.full ? 900 : 150, clock, .62f, .35f, dial.full ? 0xbe57u : 0x5a7eu, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float angle = h(1) * 2.f * kPi;
        const float eased = 1.f - (1.f - p.age) * (1.f - p.age);
        const float reach = 110.f + 680.f * std::pow(h(2), 1.25f);
        const float r = (70.f + reach * eased * drive) * s;
        const bool large = h(3) < .4f;
        const float length = (large ? 34.f + 110.f * h(4) * (1.2f - p.age) : 10.f + 18.f * h(4)) * s;
        const float thick = (large ? 3.f + 9.f * h(5) * h(5) : 3.f + 4.f * h(5)) * s * .5f;
        const float a = dial.alpha * std::min({1.f, p.age * 5.f, (1.f - p.age) * 4.f}) * (large ? .85f : .6f);
        if (a < .01f) return;
        // Out past the dial they are out of focus: wider, fainter and already in their last colour.
        const float outside = std::clamp((r / s - 440.f) / 160.f, 0.f, 1.f);
        const float wide = thick + 2.2f * s * outside;
        const SkPoint blunt = polar(center, r, angle), point = polar(center, r + length * (1.f - .45f * outside), angle);
        const SkVector side{-std::sin(angle) * wide, std::cos(angle) * wide};
        SkPathBuilder wedge;
        wedge.moveTo(blunt + side).lineTo(blunt - side).lineTo(point - side * .12f).lineTo(point + side * .12f).close();
        // Deep inside they are still behind the haze.
        const float shown = std::clamp((r / s - 90.f) / 110.f, .25f, 1.f);
        const float hue = large ? p.age * .78f : .5f + .5f * p.age;
        const float faint = (1.f - .45f * outside) * thick / wide * (dial.full ? 1.f : .55f);
        paint.setColor4f(withAlpha(colorAt(hue + (1.f - hue) * .8f * outside), a * shown * faint));
        canvas.drawPath(wedge.detach(), paint);
    });
    if (!dial.full) return;
    forEachParticle(420, clock * .7, 1.1f, .4f, 0x59a2u, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const float r = (120.f + 520.f * std::sqrt(h(2)) * (.6f + .4f * p.age)) * s;
        const SkPoint at = polar(center, r, h(1) * 2.f * kPi);
        const float size = (.8f + 2.6f * h(3) * h(3)) * s;
        const float a = dial.alpha * std::min({1.f, p.age * 4.f, (1.f - p.age) * 3.f});
        const SkColor4f tint = mix(colors.young, SkColor4f{1, 1, 1, 1}, .3f * h(4));
        if (size > 1.4f * s) {
            paint.setAlphaf(1.f);
            paint.setShader(radial(at, size * 2.4f, {withAlpha(tint, a * .85f), withAlpha(tint, a * .4f), withAlpha(tint, 0.f)},
                                   {.15f, .4f, 1.f}));
            canvas.drawCircle(at, size * 2.4f, paint);
            paint.setShader(nullptr);
        } else {
            paint.setColor4f(withAlpha(tint, a * .8f));
            canvas.drawCircle(at, size, paint);
        }
    });
    // A few larger tumbling chips.
    forEachParticle(12, clock * .6, 1.3f, .3f, 0xc41bu, [&](const Particle& p) {
        const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
        const SkPoint at = polar(center, (180.f + 330.f * h(2) + 60.f * p.age) * s, h(1) * 2.f * kPi);
        drawCube(canvas, at, (6.f + 8.f * h(3)) * s, h(4) * 6.28f + p.age, h(5) * 6.28f, h(6) * 6.28f + p.age * 2.f,
                 withAlpha(colors.spark, dial.alpha * .8f * std::min(1.f, 4.f * (1.f - p.age))), 0.f, true);
    });
}

void drawSweep(SkCanvas& canvas, const Palette& colors, const VisualizerFrame& frame, int tMs, SkPoint center,
               float radius, float unit, float alpha) {
    const SkColor4f bright = mix(colors.main[1], SkColor4f{1, 1, 1, 1}, .5f);
    const float degrees = std::fmod(float(tMs) * .09f, 360.f);
    const std::vector<SkColor4f> stops{withAlpha(colors.main[1], 0.f), withAlpha(colors.main[1], 0.f),
                                       withAlpha(colors.main[1], alpha * .32f), withAlpha(bright, alpha * .5f)};
    const std::vector<float> positions{0.f, .78f, .995f, 1.f};
    const SkGradient gradient({stops, positions, SkTileMode::kClamp}, SkGradient::Interpolation{});
    SkMatrix rotate = SkMatrix::RotateDeg(degrees, center);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setShader(SkShaders::SweepGradient(center, gradient, &rotate));
    canvas.drawCircle(center, radius, paint);
    // Contacts flare when the beam passes and fade after it.
    SkPaint blip;
    blip.setAntiAlias(true);
    blip.setBlendMode(SkBlendMode::kPlus);
    for (int index = 0; index < 14; ++index) {
        const float bearing = hash01(std::uint32_t(index), 0xb1u) * 360.f;
        const float distance = radius * (.2f + .75f * hash01(std::uint32_t(index), 0xb2u));
        const float since = std::fmod(degrees - bearing + 720.f, 360.f) / 360.f; // 0 just swept .. 1
        const float a = alpha * std::pow(1.f - since, 3.f) * (.6f + .6f * frame.level);
        if (a < .01f) continue;
        const SkPoint p = polar(center, distance, bearing * kPi / 180.f);
        const float r = 14.f * unit;
        blip.setShader(radial(p, r, {withAlpha(bright, a), withAlpha(colors.accent[0], a * .5f),
                                     withAlpha(colors.accent[0], 0.f)},
                              {0.f, .3f, 1.f}));
        canvas.drawCircle(p, r, blip);
    }
}
} // namespace

void drawHudRadar(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs,
                  float width, float height, float alpha) {
    if (visualizer.variant == VisualizerVariant::Pulse) {
        drawRadarPulse(canvas, visualizer, frame, tMs, width, height, alpha);
        return;
    }
    const float unit = std::min(width / 1920.f, height / 1080.f);
    const auto colors = palette(visualizer);
    const SkPoint center{width * .5f, height * .5f};
    const Stage stage = stageFor(visualizer, center, width, height);
    if (visualizer.background) drawBackground(canvas, colors, stage.map(center), width, height, unit, alpha);
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stage.matrix);

    const float seconds = float(double(tMs) / 1000.0);
    const float zoom = unit * (.99f + .035f * swing(frame.low)); // the camera leans in with the bass
    const Dial dial{center, zoom, alpha, true};
    {
        BloomLayer bloom(canvas, {{2.5f * unit, .45f}, {22.f * unit, .35f}});
        const float side = std::min(755.f * zoom, width * .404f);
        for (const float direction : {-1.f, 1.f}) {
            if (!visualizer.decor) break;
            const Dial satellite{{center.x() + direction * side, center.y()}, zoom * .3f, alpha * .8f, false};
            // They stand further away, out of focus.
            SkPaint soft;
            soft.setBlendMode(SkBlendMode::kPlus);
            soft.setImageFilter(SkImageFilters::Blur(2.2f * unit, 2.2f * unit, nullptr));
            const float reach = 640.f * satellite.scale;
            const SkRect around = SkRect::MakeLTRB(satellite.center.x() - reach, satellite.center.y() - reach,
                                                   satellite.center.x() + reach, satellite.center.y() + reach);
            SkAutoCanvasRestore restore(&canvas, false);
            canvas.saveLayer(around, &soft);
            canvas.clipRect(around);
            drawDial(canvas, colors, frame, visualizer, seconds, satellite);
            drawBurst(canvas, colors, frame, tMs + int(direction * 700.f), satellite);
        }
        drawDial(canvas, colors, frame, visualizer, seconds, dial);
        if (visualizer.variant == VisualizerVariant::Sweep)
            drawSweep(canvas, colors, frame, tMs, center, 450.f * zoom, unit, alpha);
        if (visualizer.decor) drawBurst(canvas, colors, frame, tMs, dial);
        bloom.finish();
    }
    if (visualizer.cover) drawCover(canvas, *visualizer.cover, center, 150.f * unit, alpha);
    if (visualizer.progress)
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, 374.f * unit, colors.main[2], colors.accent[0],
                        unit, alpha);
}

} // namespace subtitle::skia::viz
