// Preset "audio_tunnel", shape "pulse": not modelled on a template. A flight through a round
// tunnel whose wall is a keyboard: the bass along the bottom, rising in pitch up both sides to
// the treble at the top. A note lights its own strip of the wall for as long as it sounds and
// flies past the camera; where nothing sounds the wall stays dark. Beats throw the camera
// forward and leave light on the wall: a whole ring on the first beat of a bar, then one part of
// it after the other, clockwise from the top. The wall is cut into as many parts as the song is
// counted in - four, three or two, six in 6/8 - and the rim round the far end shows them too.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"

#include <algorithm>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0x8d5bff), rgb(0xff4fc8), rgb(0x2a0f5c), rgb(0x06030f)};

constexpr int kBands = 40; // on either side
constexpr double kSliceMs = 36.0;
constexpr float kStep = kPi / float(kBands);

// How far the camera has flown: a steady pace plus a leap on every beat. Never backwards.
float flown(const VisualizerFeatures& features, double audioMs) {
    const float now = float(audioMs / 1000.0);
    float distance = .72f * now;
    for (const VisualizerBeat& beat : features.beats) {
        const float since = now - beat.seconds;
        if (since <= 0.f) break;
        distance += .34f * beat.strength * (beat.bar ? 1.25f : 1.f) * (1.f - std::exp(-since / .11f));
    }
    return distance;
}

SkColor4f pitchColor(const PulsePalette& colors, float pitch) {
    return pitch < .5f ? mix(colors.a, colors.b, pitch * 2.f)
                       : mix(colors.b, SkColor4f{1.f, .86f, .72f, 1.f}, (pitch - .5f) * 1.3f);
}

void addQuad(SkPathBuilder& path, SkPoint center, float inner, float outer, float from, float to) {
    path.moveTo(polar(center, inner, from)).lineTo(polar(center, outer, from));
    path.lineTo(polar(center, outer, to)).lineTo(polar(center, inner, to)).close();
}

struct Slice {
    float radius = 0;
    std::vector<float> levels;
};
} // namespace

void drawTunnelPulse(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame&, int tMs, float width,
                     float height, float alpha) {
    const auto colors = pulsePalette(visualizer, kOwn);
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs), seconds = now / 1000.0;
    const float unit = std::min(width, height) / 1080.f;
    const Rhythm beat = rhythmAt(features, now);
    const SkPoint middle{width * .5f, height * .5f};
    const Stage stage = stageFor(visualizer, middle, width, height);
    const float beyond = stage.reach(middle, std::hypot(width, height) * .5f) * 1.05f;
    // A smaller tunnel does not grow to fill the picture: it fades away where it used to leave it.
    const float ends = std::hypot(width, height) * .5f * 1.05f, small = std::clamp((1.f - visualizer.scale) / .25f, 0.f, 1.f);
    const auto presence = [&](float radius) {
        return 1.f - small * std::clamp((radius / ends - .55f) / .45f, 0.f, 1.f);
    };
    const float start = 128.f * unit; // where the wall leaves the dark at the end of the tunnel
    const SkPoint center{width * .5f + 16.f * unit * smoothNoise(seconds * .23, 71u),
                         height * .5f + 10.f * unit * smoothNoise(seconds * .19, 72u)};
    const float here = flown(features, now);
    const auto radiusAt = [&](double ms) { return start * std::exp(1.12f * (here - flown(features, ms))); };

    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stage.matrix);
    SkPaint paint;
    if (visualizer.background) {
        paint.setShader(radial(center, beyond,
                               {withAlpha(mix(colors.bgOuter, colors.bgInner, .8f + .2f * beat.energy), alpha),
                                withAlpha(mix(colors.bgOuter, colors.bgInner, .45f), alpha), withAlpha(colors.bgOuter, alpha)},
                               {.08f, .45f, 1.f}));
        canvas.drawPaint(paint);
    }

    // The wall's own seams: they show the space, and the wider ones where a beat's part begins.
    paint.setAntiAlias(true);
    paint.setBlendMode(SkBlendMode::kPlus);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeWidth(1.3f * unit);
    const float seams = small > 0.f ? ends : beyond;
    paint.setShader(radial(center, seams,
                           {withAlpha(colors.a, 0.f), withAlpha(colors.a, alpha * .26f), withAlpha(colors.a, alpha * .10f * (1.f - small))},
                           {start / seams, .35f, 1.f}));
    const int division = visualizer.beatDivision, parts = beatsPerBar(features) * division;
    const float part = 2.f * kPi / float(parts), top = -kPi * .5f;
    const int between = std::max(16 / parts, 1);
    for (int seam = 0; seam < parts * between; ++seam) {
        const float angle = top + float(seam) * part / float(between);
        paint.setStrokeWidth((seam % between == 0 ? 3.2f : 1.3f) * unit);
        canvas.drawLine(polar(center, start, angle), polar(center, beyond, angle), paint);
    }
    paint.setShader(nullptr);

    const NoteMap notes(features, kBands, 50.f, 4200.f);
    std::vector<Slice> slices{{start, notes.at(now, 2)}};
    for (auto k = std::int64_t(std::floor(now / kSliceMs)); k >= 0; --k) {
        Slice slice{radiusAt(double(k) * kSliceMs), notes.at(double(k) * kSliceMs, 2)};
        const bool gone = slices.back().radius > beyond;
        slices.push_back(std::move(slice));
        if (gone) break;
    }

    const float raise = .26f * std::min(visualizer.intensity, 1.6f);
    LightMap wall(5, 7), sides(5, 5);
    for (std::size_t s = 0; s + 1 < slices.size(); ++s) {
        const Slice& far = slices[s];
        const Slice& near = slices[s + 1]; // older, so further along
        const float seen = std::min(far.radius / beyond, 1.f), fade = (1.f - .55f * seen * seen) * presence(far.radius);
        if (fade <= 0.f) continue;
        for (int band = 0; band < kBands; ++band) {
            const float level = far.levels[std::size_t(band)];
            if (level < .07f) continue;
            const float pitch = float(band) / float(kBands - 1), shine = std::min(.2f + 1.0f * level, 1.f) * fade;
            const float before = near.levels[std::size_t(band)];
            for (const float side : {1.f, -1.f}) {
                const float middle = kPi * .5f + side * (float(band) + .5f) * kStep, half = kStep * .4f;
                // A block standing out of the wall as far as the note is loud: its top...
                const float in = 1.f - raise * level;
                if (SkPathBuilder* into = wall.at(pitch, shine))
                    addQuad(*into, center, far.radius * in, near.radius * in, middle - half, middle + half);
                // ...and the end facing the camera, where the note was not yet this loud.
                if (before < level - .05f)
                    if (SkPathBuilder* into = sides.at(pitch, shine * .75f))
                        addQuad(*into, center, near.radius * in, near.radius * (1.f - raise * std::max(before, 0.f)),
                                middle - half, middle + half);
            }
        }
    }

    {
        BloomLayer bloom(canvas, unit, .55f + .3f * beat.punch, 1.4f);
        SkPaint fill;
        fill.setAntiAlias(true);
        fill.setBlendMode(SkBlendMode::kPlus);
        sides.forEach([&](float pitch, float brightness, const SkPath& path) {
            fill.setColor4f(withAlpha(pitchColor(colors, pitch), alpha * brightness * .5f));
            canvas.drawPath(path, fill);
        });
        wall.forEach([&](float pitch, float brightness, const SkPath& path) {
            fill.setColor4f(withAlpha(mix(pitchColor(colors, pitch), kWhite, .4f * brightness * brightness),
                                      alpha * brightness * .85f));
            canvas.drawPath(path, fill);
        });

        // Beats: light racing outwards with the wall, over the part whose turn it is.
        const auto around = [&](float radius, int which, float gap) {
            SkPathBuilder arc;
            arc.addArc(SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius, center.y() + radius),
                       (top + (float(which) + gap) * part) * 180.f / kPi, part * (1.f - 2.f * gap) * 180.f / kPi);
            return arc.detach();
        };
        const auto placeOf = [&](const Strike& one) {
            const float turn = one.target - std::floor(one.target + 1e-3f);
            return int(std::lround(std::max(turn, 0.f) * float(parts))) % parts;
        };
        const auto struck = strikes(features, parts, division, float(seconds));
        for (auto one = struck.rbegin(); one != struck.rend() && seconds - one->seconds < 4.0; ++one) {
            const float radius = radiusAt(double(one->seconds) * 1000.0);
            if (radius > beyond) break;
            const float close = radius / beyond, thick = one->bar ? 4.5f : one->beat ? 3.5f : 2.f;
            const float strength = alpha * (one->bar ? 1.f : one->beat ? .9f : .5f) * (.6f + .4f * beat.energy)
                                 * (1.f - .55f * close) * presence(radius);
            if (one->bar) {
                SkPathBuilder ring;
                ring.addCircle(center.x(), center.y(), radius);
                strokeHot(canvas, ring.detach(), colors.b, (thick + 9.f * close) * unit, strength * .7f, .75f);
            }
            strokeHot(canvas, around(radius, placeOf(*one), .04f), one->bar ? colors.b : mix(colors.a, kWhite, .15f),
                      (thick + 15.f * close) * unit, strength, .75f);
        }

        // Dust streaming past, stretched by every leap.
        paint.setStrokeCap(SkPaint::kRound_Cap);
        const float speed = beat.punch;
        if (visualizer.decor) forEachParticle(110, double(here) * .55, 1.f, .4f, 0x3d71u, [&](const Particle& p) {
            const auto h = [&](std::uint32_t salt) { return hash01(p.seed, salt); };
            const float radius = start * 1.05f * std::pow(beyond / start, p.age * (.75f + .5f * h(1)));
            const float angle = h(2) * 2.f * kPi, length = radius * (.015f + .22f * speed) * (.4f + h(3));
            paint.setStrokeWidth((.8f + 2.6f * radius / beyond * h(4)) * unit);
            paint.setColor4f(withAlpha(mix(h(5) < .5f ? colors.a : colors.b, kWhite, .6f),
                                       alpha * std::min(p.age * 6.f, 1.f) * (1.f - p.age) * (.2f + .55f * h(6)) * presence(radius)));
            canvas.drawLine(polar(center, radius, angle), polar(center, radius + length, angle), paint);
        });

        // The far end, where every note is born: the beat shines through it.
        const float swell = start * (1.f + .05f * beat.punch - .05f * beat.inhale);
        SkPaint glow;
        glow.setBlendMode(SkBlendMode::kPlus);
        const float light = alpha * (.18f + .15f * beat.energy + .55f * beat.punch);
        glow.setShader(radial(center, swell * 2.6f,
                              {withAlpha(mix(colors.b, kWhite, .3f), light), withAlpha(colors.b, light * .7f), withAlpha(colors.a, 0.f)},
                              {.3f, .42f, 1.f}));
        canvas.drawCircle(center, swell * 2.6f, glow);
        SkPaint disc;
        disc.setAntiAlias(true);
        disc.setColor4f(withAlpha(mix(colors.bgOuter, SkColor4f{0, 0, 0, 1}, .5f), alpha));
        canvas.drawCircle(center, swell, disc);
        if (visualizer.cover) drawCover(canvas, visualizer, center, swell * .94f, alpha);
        SkPathBuilder rim;
        rim.addCircle(center.x(), center.y(), swell);
        strokeHot(canvas, rim.detach(), mix(colors.a, kWhite, .25f), 2.f * unit, alpha * .45f, .8f);
        // Which beat of the bar this is.
        for (int which = 0; which < parts; ++which) {
            const bool on = !struck.empty() && placeOf(struck.back()) == which;
            strokeHot(canvas, around(swell + 9.f * unit, which, .07f), on ? (which == 0 ? colors.b : mix(colors.a, kWhite, .4f)) : colors.a,
                      (on ? 5.f + 5.f * beat.punch : 2.f) * unit, alpha * (on ? .75f + .25f * beat.punch : .22f), .8f);
        }
    }
    if (visualizer.progress)
        drawProgressArc(canvas, progressAt(visualizer, tMs), center, start * .84f, withAlpha(colors.a, .3f), colors.b, unit,
                        alpha);
}

} // namespace subtitle::skia::viz
