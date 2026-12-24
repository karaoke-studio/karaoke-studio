// Preset "star_clock": not modelled on a template. A weightless clock that measures the song. It
// has no marks and no figures. Its sweeping hand goes round once a bar and writes what it hears on
// the dial, low notes near the middle and high ones at the edge; the writing fades until the hand
// comes by again, so the dial always shows the last bar. A second hand goes round in eight bars, and
// the short one in the whole song. What sounds right now stands as rays all round the case. The
// movement - gears behind, rings tumbling round the dial - goes on by one notch a beat.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"

#include <algorithm>
#include <array>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0xffa63d), rgb(0x46c8ff), rgb(0x10203c), rgb(0x04060d)};

constexpr int kBands = 30, kRays = 40;
constexpr float kStep = .025f; // seconds of sound to one stroke of the writing
constexpr float kPhraseBars = 8.f;

// The clock's own time: bars so far, as a continuous number that is whole on every first beat.
// Within a beat the hand hurries away from it and lingers before the next.
class BarClock {
public:
    BarClock(const VisualizerFeatures& features, float until) {
        if (features.beats.size() >= 2) steps_ = strikes(features, beatsPerBar(features), 1, until);
        if (steps_.size() >= 2) {
            const std::size_t last = steps_.size() - 1, first = last > 8 ? last - 8 : 0;
            before_ = (steps_[1].target - steps_[0].target) / std::max(steps_[1].seconds - steps_[0].seconds, .05f);
            after_ = (steps_[last].target - steps_[first].target) / std::max(steps_[last].seconds - steps_[first].seconds, .05f);
        }
    }
    float at(float seconds) const {
        if (steps_.empty()) return seconds * before_;
        if (seconds < steps_.front().seconds) return steps_.front().target + (seconds - steps_.front().seconds) * before_;
        const auto next = std::upper_bound(steps_.begin(), steps_.end(), seconds,
                                           [](float value, const Strike& one) { return value < one.seconds; });
        const Strike& from = *(next - 1);
        if (next == steps_.end()) return from.target + (seconds - from.seconds) * after_;
        const float share = (seconds - from.seconds) / std::max(next->seconds - from.seconds, .02f);
        return from.target + (next->target - from.target) * (.4f * share + .6f * (1.f - std::pow(1.f - share, 2.6f)));
    }

private:
    std::vector<Strike> steps_;
    float before_ = .5f, after_ = .5f; // bars a second outside the grid
};

float angleOf(float turns) { return (turns - std::floor(turns)) * 2.f * kPi - kPi * .5f; }

// The dial leans in space: the plane through `center`, seen from `distance`.
SkMatrix leaning(SkPoint center, float aboutX, float aboutY, float distance) {
    const float sx = std::sin(aboutX), cx = std::cos(aboutX), sy = std::sin(aboutY), cy = std::cos(aboutY);
    SkMatrix matrix = SkMatrix::MakeAll(cy, sx * sy, 0.f, 0.f, cx, 0.f, -sy / distance, sx * cy / distance, 1.f);
    matrix.preTranslate(-center.x(), -center.y());
    matrix.postTranslate(center.x(), center.y());
    return matrix;
}

SkPath circle(SkPoint center, float radius) {
    SkPathBuilder path;
    path.addCircle(center.x(), center.y(), radius);
    return path.detach();
}

SkPath arc(SkPoint center, float radius, float from, float sweep) {
    SkPathBuilder path;
    path.addArc(SkRect::MakeLTRB(center.x() - radius, center.y() - radius, center.x() + radius, center.y() + radius),
                from * 180.f / kPi, sweep * 180.f / kPi);
    return path.detach();
}

// A wheel of light: a fine toothed edge, thin circles, and slender spokes in pairs. `solid` gets
// the few lengths that shine.
void addGear(SkPathBuilder& lines, SkPathBuilder& solid, SkPoint center, float radius, int teeth, float turn, float depth,
             std::uint32_t seed) {
    const float pitch = 2.f * kPi / float(teeth);
    for (int tooth = 0; tooth < teeth; ++tooth) {
        const float at = turn + float(tooth) * pitch;
        const SkPoint foot = polar(center, radius - depth, at - pitch * .28f);
        tooth == 0 ? lines.moveTo(foot) : lines.lineTo(foot);
        lines.lineTo(polar(center, radius + depth, at - pitch * .17f)).lineTo(polar(center, radius + depth, at + pitch * .17f))
            .lineTo(polar(center, radius - depth, at + pitch * .28f));
    }
    lines.close();
    for (const float share : {.90f, .60f, .57f, .18f}) lines.addCircle(center.x(), center.y(), radius * share);
    for (int spoke = 0; spoke < 3; ++spoke)
        for (const float side : {-1.f, 1.f}) {
            const float at = turn + float(spoke) * 2.f * kPi / 3.f;
            lines.moveTo(polar(center, radius * .18f, at + side * .20f)).lineTo(polar(center, radius * .57f, at + side * .065f));
            lines.moveTo(polar(center, radius * .60f, at + side * .065f)).lineTo(polar(center, radius * .90f, at + side * .045f));
        }
    for (std::uint32_t length = 0; length < 4; ++length) {
        const float from = turn + (float(length) + hash01(length, seed)) * kPi * .5f, sweep = .10f + .5f * hash01(length, seed + 9u);
        const float in = radius * (hash01(length, seed + 5u) < .5f ? .835f : .63f), out = in + radius * .035f;
        constexpr int kPoints = 10;
        for (int i = 0; i <= kPoints; ++i) {
            const SkPoint at = polar(center, out, from + sweep * float(i) / float(kPoints));
            i == 0 ? solid.moveTo(at) : solid.lineTo(at);
        }
        for (int i = kPoints; i >= 0; --i) solid.lineTo(polar(center, in, from + sweep * float(i) / float(kPoints)));
        solid.close();
    }
}

// A great ring round the clock, tumbling in space.
struct Hoop {
    float radius, lean, heading; // turned by `lean` out of the picture about an axis pointing at `heading`
    float turn;                  // along itself
    SkPoint3 at(float angle) const {
        const float x = std::cos(angle) * radius, y = std::sin(angle) * radius;
        const float across = y * std::cos(lean), depth = y * std::sin(lean);
        return {x * std::cos(heading) - across * std::sin(heading), x * std::sin(heading) + across * std::cos(heading), depth};
    }
};

// A hand: a slender blade with an open middle, `wide` at its widest, a third of the way out.
SkPath blade(SkPoint center, float angle, float from, float to, float wide) {
    const SkVector side{-std::sin(angle) * wide, std::cos(angle) * wide};
    const SkPoint near = polar(center, from, angle), belly = polar(center, from + (to - from) * .32f, angle), tip = polar(center, to, angle);
    SkPathBuilder path;
    path.moveTo(near).lineTo(belly + side).lineTo(tip).lineTo(belly - side).close();
    return path.detach();
}
} // namespace

void drawStarClock(SkCanvas& canvas, const AudioVisualizer& visualizer, const VisualizerFrame& frame, int tMs, float width,
                   float height, float alpha) {
    const auto colors = pulsePalette(visualizer, kOwn);
    const auto& features = *visualizer.features;
    const double now = double(tMs - visualizer.startMs);
    const float seconds = float(now / 1000.0), unit = std::min(width, height) / 1080.f;
    const Rhythm beat = rhythmAt(features, now);
    const BarClock clock(features, seconds + 8.f);
    const float turns = clock.at(seconds), pointing = angleOf(turns);
    const SkPoint center{width * .5f, height * .48f};
    const float dial = 318.f * unit * (1.f + .035f * beat.punch - .02f * beat.inhale);
    const float core = visualizer.cover ? .27f : .17f; // the hub, as a share of the dial
    const float reach = std::hypot(width, height) * .5f;
    const SkColor4f bright = mix(colors.a, kWhite, .55f);

    float sinceBar = 10.f, barForce = 0.f; // the bar strikes at the top
    forEachRecentBeat(features, now, 2.f, [&](const VisualizerBeat& hit, int) {
        if (hit.bar) sinceBar = seconds - hit.seconds, barForce = hit.strength * (.4f + .6f * beat.energy);
    });
    const float chime = barForce * std::exp(-sinceBar / .28f);

    const Stage stage = stageFor(visualizer, center, width, height);
    SkAutoCanvasRestore placed(&canvas, true);
    canvas.concat(stage.matrix);
    SkPaint fill;
    if (visualizer.background) {
        fill.setShader(radial(center, reach * 1.15f,
                              {withAlpha(mix(mix(colors.bgInner, colors.b, .06f), colors.a, .10f * beat.punch), alpha),
                               withAlpha(mix(colors.bgOuter, colors.bgInner, .55f + .2f * beat.punch), alpha), withAlpha(colors.bgOuter, alpha)},
                              {0.f, .42f, 1.f}));
        canvas.drawPaint(fill);
        fill.setShader(nullptr);
    }
    fill.setAntiAlias(true);
    SkPaint line;
    line.setAntiAlias(true);
    line.setStyle(SkPaint::kStroke_Style);
    line.setBlendMode(SkBlendMode::kPlus);

    // Everything leans a little and comes upright again, as something afloat.
    const float leanX = .20f * std::sin(seconds * .31f) + .10f, leanY = .24f * std::sin(seconds * .23f + 1.1f);
    const float distance = 1500.f * unit;
    const SkMatrix tilt = leaning(center, leanX, leanY, distance);

    if (visualizer.decor) {
        // The movement: pairs of wheels that go on by a tooth a beat.
        SkAutoCanvasRestore lean(&canvas, true);
        canvas.concat(leaning(center, leanX * .5f, leanY * .5f, distance * 1.3f));
        struct Wheel {
            float x, y, radius;
            int teeth;
        };
        const auto pair = [&](Wheel first, float toward, int teeth, float way, SkColor4f tint) {
            const float pitch = 2.f * kPi / float(first.teeth), turn = way * (beat.turns + .06f * seconds) * pitch;
            const float radius = first.radius * float(teeth) / float(first.teeth);
            const SkPoint a{center.x() + first.x * unit, center.y() + first.y * unit};
            const SkPoint b = polar(a, (first.radius + radius) * unit, toward);
            const float ratio = float(first.teeth) / float(teeth);
            // A tooth of one stands in a gap of the other where they meet.
            const float other = toward + kPi + kPi / float(teeth) - (turn - toward) * ratio;
            for (const auto& [at, size, count, angle] : {std::tuple{a, first.radius, first.teeth, turn}, std::tuple{b, radius, teeth, other}}) {
                SkPathBuilder lines, solid;
                addGear(lines, solid, at, size * unit, count, angle, 6.f * unit, std::uint32_t(count));
                fill.setBlendMode(SkBlendMode::kPlus);
                fill.setColor4f(withAlpha(tint, alpha * (.10f + .34f * beat.punch)));
                canvas.drawPath(solid.detach(), fill);
                line.setStrokeWidth(1.3f * unit);
                line.setColor4f(withAlpha(tint, alpha * (.15f + .30f * beat.punch)));
                canvas.drawPath(lines.detach(), line);
            }
        };
        pair({-720.f, 250.f, 430.f, 72}, -1.12f, 40, 1.f, colors.b);
        pair({740.f, -290.f, 390.f, 66}, 1.62f, 46, -1.f, colors.a);

        // Dust drifting past, thrown outwards a little by the music.
        fill.setBlendMode(SkBlendMode::kPlus);
        forEachParticle(110, motionClock(tMs, frame, 2.2f), 9.f, .5f, 0xc10cu, [&](const Particle& one) {
            const float around = hash01(one.seed, 1) * 2.f * kPi, start = std::sqrt(hash01(one.seed, 2));
            const SkPoint at = polar(center, reach * (.25f + .75f * start + .25f * one.age), around + .25f * one.age);
            const float shown = std::sin(kPi * one.age) * (.25f + .5f * hash01(one.seed, 3) + .4f * beat.punch);
            fill.setColor4f(withAlpha(hash01(one.seed, 4) < .4f ? colors.a : colors.b, alpha * std::min(shown, 1.f)));
            canvas.drawCircle(at, (.9f + 1.8f * hash01(one.seed, 5)) * unit, fill);
        });
    }

    BloomLayer bloom(canvas, unit, .50f + .35f * beat.punch, 1.3f);

    // The great rings: a pair of fine lines each, with a few solid lengths between them.
    const float notch = beat.turns * .30f;
    const std::array<Hoop, 3> hoops{{{1.17f * dial, 1.18f + .10f * std::sin(seconds * .4f), .5f + notch * .45f + seconds * .05f, notch * 1.3f},
                                     {1.37f * dial, 1.30f, 2.3f - notch * .32f - seconds * .04f, -notch},
                                     {1.56f * dial, 1.08f, 4.0f + notch * .22f + seconds * .03f, notch * .7f}}};
    const auto drawHoops = [&](bool front) {
        for (std::size_t index = 0; index < hoops.size(); ++index) {
            const Hoop& hoop = hoops[index];
            const SkColor4f tint = index == 1 ? colors.a : colors.b;
            constexpr int kPoints = 120;
            const auto seen = [&](float angle, float size) {
                const SkPoint3 at = hoop.at(angle);
                const float near = 1.f / (1.f - size * at.z() / distance);
                return std::pair{SkPoint{center.x() + at.x() * size * near, center.y() + at.y() * size * near}, at.z() / hoop.radius};
            };
            SkPathBuilder fine, solid;
            for (const float size : {1.f, 1.045f}) {
                bool open = false;
                for (int i = 0; i <= kPoints; ++i) {
                    const auto [at, depth] = seen(float(i) / float(kPoints) * 2.f * kPi, size);
                    if ((depth >= 0.f) != front) {
                        open = false;
                        continue;
                    }
                    open ? fine.lineTo(at) : fine.moveTo(at);
                    open = true;
                }
            }
            for (std::uint32_t length = 0; length < 5; ++length) {
                const float from = hoop.turn + (float(length) + .7f * hash01(length, 40u + std::uint32_t(index))) * 2.f * kPi / 5.f;
                const int cells = 3 + int(11.f * hash01(length, 50u + std::uint32_t(index)));
                for (int cell = 0; cell < cells; ++cell) {
                    const float a = from + float(cell) * .04f, b = a + .0405f;
                    const auto [p, depth] = seen(a, 1.f);
                    if ((depth >= 0.f) != front) continue;
                    solid.moveTo(p).lineTo(seen(b, 1.f).first).lineTo(seen(b, 1.045f).first).lineTo(seen(a, 1.045f).first).close();
                }
            }
            const float shown = alpha * (front ? 1.f : .42f);
            strokeHot(canvas, fine.detach(), tint, (1.3f + 1.2f * beat.punch) * unit, shown * (.55f + .3f * beat.punch), .35f);
            fill.setBlendMode(SkBlendMode::kPlus);
            fill.setColor4f(withAlpha(mix(tint, kWhite, .25f + .35f * beat.punch), shown * (.55f + .45f * beat.punch)));
            canvas.drawPath(solid.detach(), fill);
        }
    };
    drawHoops(false);

    {
        SkAutoCanvasRestore lean(&canvas, true);
        canvas.concat(tilt);

        // Now: rays all round the case, low notes at the bottom.
        {
            const NoteMap notes(features, kRays, 50.f, 5200.f);
            const auto levels = notes.at(now, 2);
            const float foot = dial + 20.f * unit, tall = 250.f * unit * std::min(visualizer.intensity, 1.3f);
            LightMap rays(8, 6);
            SkPathBuilder tips;
            constexpr int kFine = 4; // rays to a note, tallest in its middle
            const float slot = kPi / float(kRays * kFine);
            for (int ray = 0; ray < kRays * kFine; ++ray) {
                const int band = ray / kFine;
                const float off = (float(ray % kFine) + .5f) / float(kFine) * 2.f - 1.f;
                float level = levels[std::size_t(band)];
                level = level > .03f ? std::pow(level, .72f) * (1.f - .45f * std::abs(off)) : 0.f;
                const float long_ = 5.f * unit + tall * level;
                SkPathBuilder* into = rays.at((float(band) + .5f) / float(kRays), .18f + 1.35f * level);
                if (!into) continue;
                for (const float side : {1.f, -1.f}) {
                    const float at = kPi * .5f + side * (float(ray) + .5f) * slot, half = 2.1f * unit;
                    const SkVector across{-std::sin(at) * half, std::cos(at) * half};
                    const SkPoint a = polar(center, foot, at), b = polar(center, foot + long_, at);
                    into->moveTo(a - across).lineTo(b - across * .5f).lineTo(b + across * .5f).lineTo(a + across).close();
                    if (level > .25f && ray % kFine == kFine / 2) tips.addCircle(b.x(), b.y(), 2.6f * unit);
                }
            }
            fill.setBlendMode(SkBlendMode::kPlus);
            rays.forEach([&](float pitch, float brightness, const SkPath& path) {
                fill.setColor4f(withAlpha(mix(mix(colors.a, colors.b, pitch), kWhite, .45f * brightness * brightness), alpha * brightness));
                canvas.drawPath(path, fill);
            });
            fill.setColor4f(withAlpha(kWhite, alpha * .8f));
            canvas.drawPath(tips.detach(), fill);
        }

        // The dial: smoked glass.
        fill.setBlendMode(SkBlendMode::kSrcOver);
        fill.setShader(radial(center, dial, {withAlpha(mix(colors.bgOuter, colors.bgInner, .8f), alpha * .80f),
                                             withAlpha(colors.bgOuter, alpha * .78f), withAlpha(mix(colors.bgOuter, colors.b, .10f), alpha * .74f)},
                              {0.f, .75f, 1.f}));
        canvas.drawCircle(center, dial, fill);
        fill.setShader(nullptr);
        fill.setBlendMode(SkBlendMode::kPlus);

        // What the hand has written since it last came by.
        {
            const NoteMap notes(features, kBands, 55.f, 3800.f);
            const float inner = dial * (core + .10f), lane = dial * (.85f - core) / float(kBands);
            LightMap ink(6, 9);
            const auto newest = std::int64_t(std::floor(seconds / kStep));
            float to = turns;
            for (std::int64_t k = newest; k >= 0 && newest - k < 200; --k) {
                const float from = clock.at(float(k) * kStep), age = turns - from;
                if (age >= .97f) break;
                const float fade = std::pow(1.f - age / .97f, .85f) * (1.f + .8f * std::exp(-age / .05f));
                const auto levels = notes.at((double(k) + .5) * double(kStep) * 1000.0, 1);
                const float a = angleOf(from), b = a + (to - from) * 2.f * kPi + .004f;
                to = from;
                for (int band = 0; band < kBands; ++band) {
                    const float level = std::min(levels[std::size_t(band)], 1.f);
                    if (level < .07f) continue;
                    SkPathBuilder* into = ink.at((float(band) + .5f) / float(kBands), fade * (.34f + 1.1f * level));
                    if (!into) continue;
                    const float middle = inner + (float(band) + .5f) * lane, half = lane * (.16f + .46f * level);
                    into->moveTo(polar(center, middle - half, a)).lineTo(polar(center, middle + half, a))
                        .lineTo(polar(center, middle + half, b)).lineTo(polar(center, middle - half, b)).close();
                }
            }
            ink.forEach([&](float pitch, float brightness, const SkPath& path) {
                fill.setColor4f(withAlpha(mix(mix(colors.a, colors.b, pitch), kWhite, .4f * brightness * brightness), alpha * brightness * .95f));
                canvas.drawPath(path, fill);
            });
            // Light trailing behind the hand.
            const SkMatrix local = SkMatrix::RotateDeg(pointing * 180.f / kPi, center);
            const std::vector<SkColor4f> tail{withAlpha(colors.a, 0.f), withAlpha(colors.a, 0.f), withAlpha(colors.a, alpha * (.16f + .22f * beat.punch))};
            const std::vector<float> stops{0.f, .80f, 1.f};
            fill.setShader(SkShaders::SweepGradient(center, SkGradient({tail, stops, SkTileMode::kClamp}, {}), &local));
            canvas.drawCircle(center, dial, fill);
            fill.setShader(nullptr);
        }

        // The case. Every beat throws a copy of its edge towards the viewer.
        forEachRecentBeat(features, now, .9f, [&](const VisualizerBeat& hit, int) {
            const float x = (seconds - hit.seconds) / .9f, out = 1.f - std::pow(1.f - x, 2.4f);
            strokeHot(canvas, circle(center, dial * (1.f + (hit.bar ? 1.15f : .75f) * out)), hit.bar ? colors.a : colors.b,
                      ((hit.bar ? 5.f : 3.f) * (1.f - x) + 1.f) * unit,
                      alpha * hit.strength * std::pow(1.f - x, 1.7f) * (.3f + .6f * beat.energy) * (hit.bar ? 1.f : .7f), .5f);
        });
        strokeHot(canvas, circle(center, dial), colors.b, (2.6f + 4.f * beat.punch) * unit, alpha * (.7f + .3f * beat.punch), .7f);
        strokeHot(canvas, circle(center, dial + 10.f * unit), colors.b, 1.1f * unit, alpha * .5f, .3f);
        // Two weights run round the edge against each other.
        for (const float way : {1.f, -1.f})
            strokeHot(canvas, arc(center, dial + 10.f * unit, way * notch * 1.7f - (way > 0.f ? 0.f : kPi * .7f), way > 0.f ? 1.15f : .55f),
                      way > 0.f ? colors.b : colors.a, 5.f * unit, alpha * (.6f + .4f * beat.punch), .5f);

        // The bar strikes at the top.
        if (chime > .02f) {
            const SkPoint top = polar(center, dial, -kPi * .5f);
            const float high = (180.f + 260.f * chime) * unit, wide = (7.f + 26.f * chime) * unit;
            SkPathBuilder ray;
            ray.moveTo(top.x() - wide, top.y()).lineTo(top.x(), top.y() - high).lineTo(top.x() + wide, top.y()).lineTo(top.x(), top.y() + high * .3f).close();
            fill.setShader(radial(top, high, {withAlpha(mix(colors.a, kWhite, .6f), alpha * std::min(chime, 1.f)), withAlpha(colors.a, alpha * .5f * chime),
                                              withAlpha(colors.a, 0.f)}, {0.f, .25f, 1.f}));
            canvas.drawPath(ray.detach(), fill);
            fill.setShader(nullptr);
        }

        // The hands: the whole song, the phrase, the bar.
        const float hub = dial * (core + .025f * beat.punch);
        const auto open = [&](float angle, float to, float wide, SkColor4f tint, float strength) {
            const SkPath shape = blade(center, angle, hub * 1.15f, to, wide);
            SkPaint dark;
            dark.setAntiAlias(true);
            dark.setColor4f(withAlpha(colors.bgOuter, alpha * .55f));
            canvas.drawPath(shape, dark);
            fill.setColor4f(withAlpha(tint, alpha * .28f * strength));
            canvas.drawPath(shape, fill);
            strokeHot(canvas, shape, tint, 3.f * unit, alpha * strength, .6f);
        };
        const float song = progressAt(visualizer, tMs);
        if (visualizer.progress) {
            strokeHot(canvas, circle(center, dial * (core + .065f)), colors.a, 1.2f * unit, alpha * .3f, .2f);
            strokeHot(canvas, arc(center, dial * (core + .065f), -kPi * .5f, std::max(song, .002f) * 2.f * kPi), colors.a, 4.f * unit, alpha * .95f, .6f);
        }
        open(-kPi * .5f + song * 2.f * kPi, dial * (core + .39f), 15.f * unit, mix(colors.a, kWhite, .15f), .95f);
        open(angleOf(turns / kPhraseBars), dial * .84f, 10.f * unit, mix(colors.b, kWhite, .2f), .95f);
        SkPathBuilder needle;
        needle.moveTo(polar(center, dial * (core + .13f), pointing + kPi)).lineTo(polar(center, hub, pointing + kPi));
        needle.moveTo(polar(center, hub, pointing)).lineTo(polar(center, dial * 1.06f, pointing));
        strokeHot(canvas, needle.detach(), bright, (3.4f + 4.f * beat.punch) * unit, alpha, .95f);
        strokeHot(canvas, circle(polar(center, dial * (core + .13f) + 11.f * unit, pointing + kPi), 11.f * unit), bright, 3.f * unit, alpha * .9f, .7f);
        drawHotDot(canvas, polar(center, dial * 1.06f, pointing), (6.f + 9.f * beat.punch) * unit, colors.a, alpha);

        // The spring that drives it all, tightened before a beat and let go on it.
        if (!visualizer.cover) {
            fill.setShader(radial(center, hub * 1.5f, {withAlpha(mix(colors.a, kWhite, .7f), alpha * (.45f + .55f * beat.punch)),
                                                       withAlpha(colors.a, alpha * (.20f + .40f * beat.punch)), withAlpha(colors.a, 0.f)}, {0.f, .35f, 1.f}));
            canvas.drawCircle(center, hub * 1.5f, fill);
            fill.setShader(nullptr);
            SkPathBuilder spring;
            constexpr int kPoints = 150;
            const float coils = 3.2f + 1.1f * beat.inhale - .5f * beat.punch;
            for (int i = 0; i <= kPoints; ++i) {
                const float share = float(i) / float(kPoints);
                const SkPoint at = polar(center, hub * (.14f + .80f * share), notch * 2.f + share * coils * 2.f * kPi);
                i == 0 ? spring.moveTo(at) : spring.lineTo(at);
            }
            strokeHot(canvas, spring.detach(), bright, 1.8f * unit, alpha * .8f, .5f);
        }
        strokeHot(canvas, circle(center, hub), colors.a, (2.4f + 2.f * beat.punch) * unit, alpha * .95f, .6f);
        if (visualizer.cover) {
            // The cover must hide the hands' roots without glowing itself.
            SkPaint dark;
            dark.setAntiAlias(true);
            dark.setColor4f(withAlpha(colors.bgOuter, alpha));
            canvas.drawCircle(center, hub, dark);
        }
    }
    drawHoops(true);
    bloom.finish();
    if (visualizer.cover) drawCover(canvas, visualizer, center, dial * (core - .01f), alpha);
}

} // namespace subtitle::skia::viz
