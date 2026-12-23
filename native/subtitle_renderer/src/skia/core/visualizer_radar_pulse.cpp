// Preset "hud_radar", shape "pulse": not modelled on a template. A sonar that sends the music out.
// The spectrum of this very moment stands all round a small screen, low notes at the bottom and
// rising up both sides. Four times a beat the notes that are sounding leave as a ring of echoes;
// every beat shoves all of them outwards, so the rhythm is seen as rings racing out of the
// picture. The hand strikes once a beat and is back at the top on every bar, so the
// screen is cut in four, three or two as the song is counted (in six for 6/8).
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0x2dffc0), rgb(0xff8a3c), rgb(0x0c2b3a), rgb(0x040810)};

constexpr int kBands = 32;
constexpr float kSlot = kPi / float(kBands); // the angle one note takes
constexpr float kEchoSeconds = 1.9f;

// 0 before a beat, a little over 1 just after it, then 1: the movement of something struck.
float strike(float since) {
    const float x = std::clamp(since / .22f, 0.f, 1.f) - 1.f;
    return 1.f + 2.6f * x * x * x + 1.6f * x * x;
}

// The song's bar: how many beats it has, and into how many parts the screen is cut for it.
int beatsPerBar(const VisualizerFeatures& features) {
    std::vector<int> lengths;
    int last = -1;
    for (int i = 0; i < int(features.beats.size()); ++i) {
        if (!features.beats[std::size_t(i)].bar) continue;
        if (last >= 0) lengths.push_back(i - last);
        last = i;
    }
    if (lengths.empty()) return 4;
    // A pause can cut a bar short; most of them are whole.
    std::nth_element(lengths.begin(), lengths.begin() + std::ptrdiff_t(lengths.size() / 2), lengths.end());
    return std::clamp(lengths[lengths.size() / 2], 2, 6);
}

// One strike of the hand: when, and where it lands in turns - whole on the first beat of a bar.
struct Strike {
    float seconds = 0, target = 0;
    bool bar = false, beat = true; // `beat` is false for the steps in between, in 6/8
};
std::vector<Strike> strikes(const VisualizerFeatures& features, int parts, int division, float until) {
    std::vector<Strike> out;
    float target = 0.f;
    for (std::size_t i = 0; i < features.beats.size() && features.beats[i].seconds <= until; ++i) {
        const VisualizerBeat& beat = features.beats[i];
        target = beat.bar ? std::floor(target + 1.f - 1e-3f) : target + 1.f / float(parts);
        out.push_back({beat.seconds, target, beat.bar, true});
        if (division < 2 || i + 1 >= features.beats.size()) continue;
        const float step = (features.beats[i + 1].seconds - beat.seconds) / float(division);
        for (int k = 1; k < division && beat.seconds + step * float(k) <= until && step < 1.f; ++k) {
            target += 1.f / float(parts);
            out.push_back({beat.seconds + step * float(k), target, false, false});
        }
    }
    return out;
}

float handAt(const std::vector<Strike>& struck, float seconds) {
    float hand = 0.f, target = 0.f;
    for (const Strike& one : struck) {
        hand += (one.target - target) * strike(seconds - one.seconds);
        target = one.target;
    }
    return hand;
}

// How far echoes have been carried by a given moment: slowly all the time, a shove on every beat.
float driftAt(const VisualizerFeatures& features, float seconds) {
    float drift = .30f * seconds;
    for (const VisualizerBeat& beat : features.beats) {
        if (beat.seconds > seconds) break;
        drift += (.12f + .16f * beat.strength) * (1.f - std::exp(-(seconds - beat.seconds) / .11f));
    }
    return drift;
}

// The moments echoes leave at: every quarter of a beat (every sixth in 6/8), or eight times a
// second without a grid.
std::vector<float> departures(const VisualizerFeatures& features, int parts, float from, float to) {
    std::vector<float> out;
    const auto& beats = features.beats;
    const auto add = [&](float at) {
        if (at >= std::max(from, 0.f) && at <= to) out.push_back(at);
    };
    if (beats.size() < 2) {
        for (float i = std::floor(from * 8.f); i <= to * 8.f; i += 1.f) add(i / 8.f);
        return out;
    }
    for (std::size_t i = 0; i < beats.size(); ++i) {
        const float length = i + 1 < beats.size() ? beats[i + 1].seconds - beats[i].seconds : beats[i].seconds - beats[i - 1].seconds;
        for (int part = 0; part < parts; ++part) add(beats[i].seconds + length * float(part) / float(parts));
    }
    return out;
}

SkColor4f pitchColor(const PulsePalette& colors, float pitch) {
    const SkColor4f middle = mix(colors.a, colors.b, .25f);
    return pitch < .3f ? mix(colors.b, middle, pitch / .3f)
                       : mix(middle, mix(colors.a, SkColor4f{.42f, .78f, 1.f, 1.f}, .85f), (pitch - .3f) / .7f);
}

SkPath circle(SkPoint center, float radius) {
    SkPathBuilder path;
    path.addCircle(center.x(), center.y(), radius);
    return path.detach();
}

// The middle of a note's place on one of the two sides.
float placeOf(int band, float side) { return kPi * .5f + side * (float(band) + .5f) * kSlot; }

// A piece of a ring, as thin or thick as asked; its long sides follow the circle.
void addBlock(SkPathBuilder& path, SkPoint center, float near, float far, float middle, float half) {
    path.moveTo(polar(center, near, middle - half)).lineTo(polar(center, far, middle - half))
        .lineTo(polar(center, far / std::cos(half * .5f), middle)).lineTo(polar(center, far, middle + half))
        .lineTo(polar(center, near, middle + half)).lineTo(polar(center, near, middle)).close();
}
} // namespace

void drawRadarPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs, float width,
                    float height, float alpha) {
    const auto colors = pulsePalette(visualizer, kOwn);
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs);
    const float seconds = float(now / 1000.0), unit = std::min(width, height) / 1080.f;
    const Rhythm beat = rhythmAt(features, now);
    const SkPoint center{width * .5f, height * .472f};
    const float reach = std::hypot(width, height) * .5f;
    // Beats move the screen; how tall the notes stand is the sound's alone.
    const float rim = 196.f * unit * (.9f + .1f * beat.energy) * (1.f + .085f * beat.punch - .06f * beat.inhale);
    const float base = rim + 20.f * unit, tall = 232.f * unit * std::min(visualizer.intensity, 1.2f);
    const int division = visualizer.beatDivision, parts = beatsPerBar(features) * division;
    const std::vector<Strike> struck = strikes(features, parts, division, seconds);
    const float pointing = handAt(struck, seconds) * 2.f * kPi - kPi * .5f;

    const Stage stage = stageFor(visualizer, center, width, height);
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stage.matrix);
    SkPaint paint;
    if (visualizer.background) {
        paint.setShader(radial(center, reach * 1.1f,
                               {withAlpha(mix(colors.bgInner, colors.a, .05f + .22f * beat.punch), alpha),
                                withAlpha(mix(colors.bgOuter, colors.bgInner, .5f + .3f * beat.punch), alpha), withAlpha(colors.bgOuter, alpha)},
                               {0.f, .45f, 1.f}));
        canvas.drawPaint(paint);
        paint.setShader(nullptr);
    }
    paint.setAntiAlias(true);

    // Small crosses all over the picture, lit by the wave every beat sends out.
    if (visualizer.decor) {
        LightMap crosses(2, 6);
        const float cell = 60.f * unit;
        const auto wave = [&](float distance) {
            SkPoint light{visualizer.background ? .10f : 0.f, 0.f}; // brightness, and how much of it a bar's
            forEachRecentBeat(features, now, 1.f, [&](const VisualizerBeat& hit, int) {
                const float since = seconds - hit.seconds, front = rim + reach * 1.15f * (1.f - std::pow(1.f - since, 2.2f));
                const float off = (distance - front) / ((distance < front ? 170.f : 30.f) * unit);
                const float lit = std::exp(-off * off) * hit.strength * (hit.bar ? 1.6f : 1.1f) * std::sqrt(1.f - since) * (.35f + .65f * beat.energy);
                if (lit > light.x()) light = {lit, hit.bar ? 1.f : 0.f};
            });
            return light;
        };
        const SkRect& seen = stage.visible;
        const auto first = [cell](float middle, float edge) { return middle - std::floor((middle - edge) / cell) * cell; };
        for (float y = first(center.y(), seen.top()); y < seen.bottom(); y += cell)
            for (float x = first(center.x(), seen.left()); x < seen.right(); x += cell) {
                const float distance = std::hypot(x - center.x(), y - center.y());
                if (distance < base) continue;
                const SkPoint light = wave(distance);
                SkPathBuilder* into = crosses.at(light.y(), light.x());
                if (!into) continue;
                const float arm = (4.f + 13.f * std::min(light.x(), 1.f)) * unit, w = (.7f + 1.5f * std::min(light.x(), 1.f)) * unit;
                into->addRect(SkRect::MakeLTRB(x - arm, y - w, x + arm, y + w));
                into->addRect(SkRect::MakeLTRB(x - w, y - arm, x + w, y + arm));
            }
        SkPaint fill;
        fill.setBlendMode(SkBlendMode::kPlus);
        fill.setAntiAlias(true);
        crosses.forEach([&](float bar, float brightness, const SkPath& path) {
            fill.setColor4f(withAlpha(bar > .5f ? colors.b : colors.a, alpha * brightness * .8f));
            canvas.drawPath(path, fill);
        });
    }

    SkAutoCanvasRestore restore(&canvas, true);
    {
        const float zoom = 1.f + .03f * beat.punch - .012f * beat.inhale;
        canvas.translate(center.x(), center.y());
        canvas.scale(zoom, zoom);
        canvas.translate(-center.x(), -center.y());
    }

    // The hand's beam lies across the whole picture and jumps with it.
    {
        const std::vector<SkColor4f> tail{withAlpha(colors.a, 0.f), withAlpha(colors.a, 0.f), withAlpha(colors.a, alpha * (.05f + .05f * beat.punch)),
                                          withAlpha(colors.a, alpha * (.12f + .20f * beat.punch))};
        const std::vector<float> stops{0.f, .74f, .92f, 1.f};
        const SkMatrix local = SkMatrix::RotateDeg(pointing * 180.f / kPi, center);
        SkPaint beam;
        beam.setAntiAlias(true);
        beam.setBlendMode(SkBlendMode::kPlus);
        beam.setShader(SkShaders::Blend(SkBlendMode::kModulate,
                                        SkShaders::SweepGradient(center, SkGradient({tail, stops, SkTileMode::kClamp}, {}), &local),
                                        radial(center, reach, {kWhite, withAlpha(kWhite, .5f), withAlpha(kWhite, 0.f)}, {0.f, .4f, 1.f})));
        canvas.drawPaint(beam);
    }

    const NoteMap notes(features, kBands, 50.f, 4200.f);
    // Middling notes are lifted a little; silence stays silence.
    const auto standing = [&](double audioMs, int hold) {
        auto levels = notes.at(audioMs, hold);
        for (float& level : levels) level = level > .03f ? std::pow(level, .8f) : 0.f;
        return levels;
    };
    const auto live = standing(now, 2);
    BloomLayer bloom(canvas, unit, .5f + .4f * beat.punch, 1.3f);
    SkPaint fill;
    fill.setAntiAlias(true);
    fill.setBlendMode(SkBlendMode::kPlus);

    // The echoes: rings of the notes sounding when they left, thicker the further they get.
    {
        LightMap echoes(6, 8);
        const float carried = driftAt(features, seconds);
        for (const float left : departures(features, division > 1 ? 2 * division : 4, seconds - kEchoSeconds, seconds)) {
            const float age = (seconds - left) / kEchoSeconds, way = carried - driftAt(features, left);
            const float at = base + reach * way * (.46f + .22f * way);
            if (at > reach * 1.1f) continue;
            const auto levels = notes.at(double(left) * 1000.0 + 25.0, 1);
            const auto before = notes.at(double(left) * 1000.0 - 70.0, 1);
            const float fade = std::pow(1.f - age, .6f) * std::min(way / .05f, 1.f);
            const float thick = (7.f + 30.f * way) * unit;
            for (int band = 0; band < kBands; ++band) {
                const float level = std::min(levels[std::size_t(band)], 1.f);
                if (level < .10f) continue;
                const bool struck = level > before[std::size_t(band)] + .12f; // new notes stand out from held ones
                // Echoes stay behind the spectrum: dim until they are clear of it.
                const float clear = std::clamp((at - base - tall * live[std::size_t(band)]) / (50.f * unit), .4f, 1.f);
                const float bright = fade * clear * (struck ? .75f + .6f * level : .22f + .5f * level);
                SkPathBuilder* into = echoes.at((float(band) + .5f) / float(kBands), bright);
                if (!into) continue;
                for (const float side : {1.f, -1.f})
                    addBlock(*into, center, at, at + thick * (struck ? .7f + .6f * level : .45f), placeOf(band, side), kSlot * .42f);
            }
        }
        echoes.forEach([&](float pitch, float brightness, const SkPath& path) {
            fill.setColor4f(withAlpha(mix(pitchColor(colors, pitch), kWhite, .3f * brightness * brightness), alpha * brightness * .85f));
            canvas.drawPath(path, fill);
        });
    }

    // The wave each beat sends out, sharp at first.
    forEachRecentBeat(features, now, .8f, [&](const VisualizerBeat& hit, int) {
        const float x = (seconds - hit.seconds) / .8f;
        if (x >= 1.f) return;
        const float r = rim + reach * .9f * (1.f - std::pow(1.f - x, 2.2f)), thick = (hit.bar ? 230.f : 140.f) * unit;
        const float swell = alpha * hit.strength * std::pow(1.f - x, 1.5f) * (.25f + .75f * beat.energy) * (hit.bar ? .30f : .20f);
        const SkColor4f tint = hit.bar ? colors.b : colors.a;
        fill.setShader(radial(center, r, {withAlpha(tint, 0.f), withAlpha(tint, 0.f), withAlpha(tint, swell)}, {0.f, std::max(1.f - thick / r, 0.f), 1.f}));
        canvas.drawCircle(center, r, fill);
        fill.setShader(nullptr);
        strokeHot(canvas, circle(center, r), hit.bar ? colors.b : colors.a,
                  (hit.bar ? 9.f : 5.f) * (1.f - .6f * x) * unit, alpha * hit.strength * std::pow(1.f - x, 1.8f) * (.35f + .5f * beat.energy), .5f);
    });

    // Now: blocks stacked on every note that sounds, with a cap that drops after it.
    {
        const float block = 11.f * unit, pitch = 15.f * unit;
        std::vector<float> caps = live;
        for (int k = 1; k <= 7; ++k) {
            const float ago = .05f * float(k);
            const auto past = standing(now - 1000.0 * ago, 1);
            for (int band = 0; band < kBands; ++band)
                caps[std::size_t(band)] = std::max(caps[std::size_t(band)], past[std::size_t(band)] - 3.6f * ago * ago - .5f * ago);
        }
        LightMap blocks(8, 5);
        SkPathBuilder feet, tops;
        for (int band = 0; band < kBands; ++band)
            for (const float side : {1.f, -1.f}) {
                const float middle = placeOf(band, side), level = live[std::size_t(band)], half = kSlot * .36f;
                addBlock(feet, center, base - 6.f * unit, base - 2.f * unit, middle, half);
                const float top = tall * level;
                for (float y = 0.f; y + block * .5f < top; y += pitch)
                    if (SkPathBuilder* into = blocks.at((float(band) + .5f) / float(kBands), .55f + .45f * y / std::max(tall * .7f, 1.f)))
                        addBlock(*into, center, base + y, base + std::min(y + block, top), middle, half);
                if (caps[std::size_t(band)] > .08f) {
                    const float y = base + tall * caps[std::size_t(band)] + 6.f * unit;
                    addBlock(tops, center, y, y + 4.f * unit, middle, half);
                }
            }
        fill.setColor4f(withAlpha(colors.a, alpha * .5f));
        canvas.drawPath(feet.detach(), fill);
        blocks.forEach([&](float pitchShare, float brightness, const SkPath& path) {
            fill.setColor4f(withAlpha(mix(pitchColor(colors, pitchShare), kWhite, .35f * brightness * brightness), alpha * brightness));
            canvas.drawPath(path, fill);
        });
        fill.setColor4f(withAlpha(mix(colors.a, kWhite, .5f), alpha * .7f));
        canvas.drawPath(tops.detach(), fill);
    }

    // The screen: dark glass, with the part just struck alight.
    SkPaint glass;
    glass.setAntiAlias(true);
    glass.setColor4f(withAlpha(colors.bgOuter, alpha * .72f));
    canvas.drawCircle(center, rim, glass);
    {
        const SkRect box = SkRect::MakeLTRB(center.x() - rim, center.y() - rim, center.x() + rim, center.y() + rim);
        const float slice = 360.f / float(parts);
        for (std::size_t i = struck.size() > std::size_t(parts) ? struck.size() - std::size_t(parts) : 0; i < struck.size(); ++i) {
            const Strike& one = struck[i];
            const float shine = std::exp(-(seconds - one.seconds) / .22f) * (.4f + .6f * beat.energy) * (one.beat ? 1.f : .45f);
            SkPathBuilder wedge; // the part the hand has just swept
            wedge.moveTo(center).arcTo(box, one.target * 360.f - 90.f - slice, slice, false).close();
            fill.setColor4f(withAlpha(one.bar ? colors.b : colors.a, alpha * (.05f + .42f * shine)));
            canvas.drawPath(wedge.detach(), fill);
        }
    }
    SkPaint line;
    line.setAntiAlias(true);
    line.setStyle(SkPaint::kStroke_Style);
    line.setBlendMode(SkBlendMode::kPlus);
    line.setStrokeWidth(1.3f * unit);
    // Range circles that keep running outwards with the echoes.
    const float run = driftAt(features, seconds) * 1.6f;
    for (int i = 0; i < 3; ++i) {
        const float share = (float(i) + run - std::floor(run)) / 3.f;
        line.setColor4f(withAlpha(colors.a, alpha * .5f * std::sin(kPi * share)));
        canvas.drawCircle(center, rim * (.35f + .65f * share), line);
    }
    // The sound itself, round the hub.
    if (const int points = int(frame.waveform.size()); points >= 4) {
        SkPathBuilder path;
        for (int i = 0; i < 2 * points; ++i) {
            const float v = frame.waveform[std::size_t(i < points ? i : 2 * points - 1 - i)];
            const SkPoint at = polar(center, rim * .62f + v * 46.f * unit, float(i) / float(2 * points) * 2.f * kPi + kPi * .5f);
            i == 0 ? path.moveTo(at) : path.lineTo(at);
        }
        path.close();
        strokeHot(canvas, path.detach(), mix(colors.a, kWhite, .2f), 2.4f * unit, alpha * .8f, .5f);
    }
    // The hub swells with the bass.
    float bass = 0.f;
    for (int band = 0; band < 6; ++band) bass = std::max(bass, std::min(live[std::size_t(band)], 1.f));
    const float hub = rim * (.26f + .13f * bass);
    if (!visualizer.cover) {
        fill.setShader(radial(center, hub, {withAlpha(mix(colors.b, kWhite, .55f), alpha * (.3f + .7f * bass)),
                                            withAlpha(colors.b, alpha * (.16f + .5f * bass)), withAlpha(colors.b, alpha * .06f)},
                              {0.f, .5f, 1.f}));
        canvas.drawCircle(center, hub, fill);
        fill.setShader(nullptr);
        strokeHot(canvas, circle(center, hub), colors.b, (2.f + 3.f * bass) * unit, alpha * .8f, .5f);
    }
    SkPathBuilder needle;
    needle.moveTo(polar(center, visualizer.cover ? rim * .55f : hub, pointing)).lineTo(polar(center, rim + 14.f * unit, pointing));
    strokeHot(canvas, needle.detach(), mix(colors.a, kWhite, .35f), (4.f + 5.f * beat.punch) * unit, alpha, .9f);
    strokeHot(canvas, circle(center, rim), colors.a, (3.f + 6.f * beat.punch) * unit, alpha * (.6f + .4f * beat.punch), .7f);
    bloom.finish();
    if (visualizer.cover) drawCover(canvas, *visualizer.cover, center, rim * .5f, alpha);
    restore.restore();
    placed.restore();
    if (visualizer.progress)
        drawProgressBar(canvas, progressAt(visualizer, tMs), width * .03f, width * .97f, height * .955f,
                        mix(colors.a, kWhite, .5f), colors.a, unit, alpha);
}

} // namespace subtitle::skia::viz
