// Preset "star_clock": not modelled on a template. A watch that measures the song. It has no marks
// and no figures, faces the viewer and stays put; what moves is inside it. The movement lies in the
// dark behind the hands: a train of wheels that really mesh, a balance swinging once a beat. Every
// beat throws light on the part of it whose turn it is, clockwise round the bar and the whole of it
// on the first beat, and a wheel also shows while the notes it stands for sound, the largest for
// the lowest. The train goes on by a notch a beat, and faster the louder the music is. The sweeping
// hand goes round once a bar, a second one in eight bars, the short one in the whole song. What
// sounds right now stands as rays all round the case.
#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkSurface.h"
#include "include/effects/SkGradient.h"

#include <algorithm>
#include <array>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};
const PulsePalette kOwn{rgb(0xffa63d), rgb(0x46c8ff), rgb(0x10203c), rgb(0x04060d)};

constexpr int kRays = 40;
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

SkColor4f shade(SkColor4f color, float by) { return {color.fR * by, color.fG * by, color.fB * by, color.fA}; }

// Turned metal: the light stays where it is while the wheel goes round under it.
sk_sp<SkShader> turned(SkPoint center, SkColor4f metal, float alpha) {
    const SkColor4f low = withAlpha(shade(metal, .13f), alpha), middle = withAlpha(shade(metal, .34f), alpha),
                    high = withAlpha(mix(shade(metal, .88f), kWhite, .16f), alpha);
    const std::vector<SkColor4f> colors{middle, low, middle, high, middle, low, middle, low, high, low, middle};
    const std::vector<float> stops{0.f, .10f, .20f, .27f, .35f, .45f, .52f, .60f, .70f, .80f, 1.f};
    return SkShaders::SweepGradient(center, SkGradient({colors, stops, SkTileMode::kClamp}, {}), nullptr);
}

struct Wheel {
    SkPoint at{0, 0}; // from the middle of the dial, which is 1 wide
    int teeth = 0;
    float turn = 0;
    int spokes = 5;
    bool gold = true;
    float radius() const { return float(teeth) * .0087f; }
};
// The wheel that `driver` turns, standing in the direction `toward` from it.
Wheel driven(const Wheel& driver, int teeth, float toward, int spokes, bool gold) {
    Wheel wheel{{0, 0}, teeth, 0.f, spokes, gold};
    wheel.at = polar(driver.at, driver.radius() + wheel.radius(), toward);
    // A tooth of one stands in a gap of the other where they meet.
    wheel.turn = toward + kPi + kPi / float(teeth) - (driver.turn - toward) * float(driver.teeth) / float(teeth);
    return wheel;
}
// A smaller or larger one on the same arbor.
Wheel onArborOf(const Wheel& below, int teeth, int spokes, bool gold) { return {below.at, teeth, below.turn, spokes, gold}; }

SkPath wheelPath(SkPoint center, float radius, const Wheel& wheel, float depth) {
    SkPathBuilder path;
    const float pitch = 2.f * kPi / float(wheel.teeth);
    for (int tooth = 0; tooth < wheel.teeth; ++tooth) {
        const float at = wheel.turn + float(tooth) * pitch;
        const SkPoint foot = polar(center, radius - depth, at - pitch * .29f);
        tooth == 0 ? path.moveTo(foot) : path.lineTo(foot);
        path.lineTo(polar(center, radius + depth * .3f, at - pitch * .20f)).lineTo(polar(center, radius + depth, at - pitch * .09f))
            .lineTo(polar(center, radius + depth, at + pitch * .09f)).lineTo(polar(center, radius + depth * .3f, at + pitch * .20f))
            .lineTo(polar(center, radius - depth, at + pitch * .29f));
    }
    path.close();
    if (wheel.spokes > 0) {
        const float outer = radius * .80f, inner = radius * .30f, part = 2.f * kPi / float(wheel.spokes), arm = radius * .055f;
        for (int window = 0; window < wheel.spokes; ++window) {
            const float from = wheel.turn + float(window) * part;
            constexpr int kPoints = 10;
            const float wide = arm / outer, narrow = arm * 1.5f / inner;
            for (int i = 0; i <= kPoints; ++i) {
                const SkPoint at = polar(center, outer, from + wide + (part - 2.f * wide) * float(i) / float(kPoints));
                i == 0 ? path.moveTo(at) : path.lineTo(at);
            }
            for (int i = kPoints; i >= 0; --i)
                path.lineTo(polar(center, inner, from + narrow + (part - 2.f * narrow) * float(i) / float(kPoints)));
            path.close();
        }
    }
    path.setFillType(SkPathFillType::kEvenOdd);
    return path.detach();
}

// The inside of the watch, drawn as if fully lit.
class Movement {
public:
    Movement(SkCanvas& canvas, SkPoint center, float dial, float unit, const PulsePalette& colors)
        : canvas_(canvas), center_(center), dial_(dial), unit_(unit), jewel_(mix(colors.b, colors.a, .15f)),
          gold_(mix(colors.a, kWhite, .18f)), steel_(mix(mix(colors.b, kWhite, .35f), SkColor4f{.62f, .66f, .72f, 1.f}, .45f)),
          dark_(colors.bgOuter) {}

    SkPoint place(SkPoint at) const { return {center_.x() + at.x() * dial_, center_.y() + at.y() * dial_}; }

    // Metal of any outline: its shadow, its face, and an edge that catches the light from above.
    void metal(const SkPath& path, SkPoint middle, float reach, SkColor4f tint, float lift = 5.f) {
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setColor4f(withAlpha(shade(dark_, .4f), .55f));
        {
            SkAutoCanvasRestore shadow(&canvas_, true);
            canvas_.translate(lift * .7f * unit_, lift * unit_);
            canvas_.drawPath(path, paint);
        }
        paint.setColor4f(kWhite);
        paint.setShader(turned(middle, tint, 1.f));
        canvas_.drawPath(path, paint);
        paint.setStyle(SkPaint::kStroke_Style);
        paint.setStrokeWidth(1.5f * unit_);
        paint.setShader(linear({middle.x() - reach * .7f, middle.y() - reach * .7f}, {middle.x() + reach * .7f, middle.y() + reach * .7f},
                               {mix(tint, kWhite, .55f), shade(tint, .55f), shade(tint, .25f)}, {0.f, .5f, 1.f}));
        canvas_.drawPath(path, paint);
    }

    void jewel(SkPoint at, float radius, SkColor4f setting) {
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setShader(turned(at, setting, 1.f));
        canvas_.drawCircle(at, radius * 1.7f, paint);
        paint.setShader(radial({at.x() - radius * .3f, at.y() - radius * .35f}, radius * 1.3f,
                               {mix(jewel_, kWhite, .75f), jewel_, shade(jewel_, .25f)}, {0.f, .45f, 1.f}));
        canvas_.drawCircle(at, radius, paint);
    }

    void screw(SkPoint at, float radius, float slot) {
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setShader(turned(at, mix(steel_, kWhite, .3f), 1.f));
        canvas_.drawCircle(at, radius, paint);
        paint.setShader(nullptr);
        paint.setColor4f(shade(dark_, .5f));
        paint.setStyle(SkPaint::kStroke_Style);
        paint.setStrokeWidth(radius * .32f);
        canvas_.drawLine(polar(at, radius * .85f, slot), polar(at, radius * .85f, slot + kPi), paint);
    }

    void wheel(const Wheel& wheel) {
        const SkPoint at = place(wheel.at);
        const float radius = wheel.radius() * dial_;
        const SkColor4f tint = wheel.gold ? gold_ : steel_;
        metal(wheelPath(at, radius, wheel, .0085f * dial_), at, radius, tint);
        SkPaint groove;
        groove.setAntiAlias(true);
        groove.setStyle(SkPaint::kStroke_Style);
        groove.setStrokeWidth(1.1f * unit_);
        groove.setColor4f(shade(tint, .75f));
        canvas_.drawCircle(at, radius * .87f, groove);
        jewel(at, std::max(radius * .085f, 4.f * unit_), tint);
    }

    // The ground plate, finished in overlapping rounds.
    void plate() {
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setShader(radial(center_, dial_, {shade(steel_, .20f), shade(steel_, .12f), shade(steel_, .05f)}, {0.f, .6f, 1.f}));
        canvas_.drawCircle(center_, dial_, paint);
        paint.setShader(nullptr);
        const float scale = .098f * dial_ / kCell;
        SkMatrix local = SkMatrix::Scale(scale, scale);
        local.postTranslate(center_.x(), center_.y());
        paint.setShader(SkShaders::Blend(SkBlendMode::kDstIn, SkShaders::Color(withAlpha(steel_, .16f), nullptr),
                                         rounds()->makeShader(SkTileMode::kRepeat, SkTileMode::kRepeat, SkSamplingOptions(SkFilterMode::kLinear, SkMipmapMode::kLinear), &local)));
        canvas_.drawCircle(center_, dial_, paint);
    }

    // A bar carrying the bearings of two arbors.
    void bridge(SkPoint from, SkPoint to, float half) {
        const SkPoint a = place(from), b = place(to);
        const float along = std::atan2(b.y() - a.y(), b.x() - a.x()), wide = half * dial_, waist = wide * .62f;
        const SkVector side{-std::sin(along), std::cos(along)};
        const SkPoint middle{(a.x() + b.x()) * .5f, (a.y() + b.y()) * .5f};
        const auto box = [wide](SkPoint at) { return SkRect::MakeLTRB(at.x() - wide, at.y() - wide, at.x() + wide, at.y() + wide); };
        const float degrees = along * 180.f / kPi;
        SkPathBuilder path;
        path.arcTo(box(a), degrees + 90.f, 180.f, true);
        path.quadTo(middle - side * waist, polar(b, wide, along - kPi * .5f));
        path.arcTo(box(b), degrees - 90.f, 180.f, false);
        path.quadTo(middle + side * waist, polar(a, wide, along + kPi * .5f));
        path.close();
        metal(path.detach(), middle, SkPoint::Distance(a, b) * .5f + wide, shade(steel_, .8f), 7.f);
        jewel(a, wide * .36f, gold_);
        jewel(b, wide * .36f, gold_);
        screw(middle, wide * .27f, along + .8f);
    }

    // Swings to and fro, weighted with screws round its rim.
    void balance(SkPoint where, float size, float swing) {
        const SkPoint at = place(where);
        const float radius = size * dial_;
        SkPathBuilder path;
        path.addCircle(at.x(), at.y(), radius);
        for (int window = 0; window < 3; ++window) {
            const float part = 2.f * kPi / 3.f, from = swing + float(window) * part, outer = radius * .86f, inner = radius * .20f;
            constexpr int kPoints = 14;
            for (int i = 0; i <= kPoints; ++i) {
                const SkPoint edge = polar(at, outer, from + .07f + (part - .14f) * float(i) / float(kPoints));
                i == 0 ? path.moveTo(edge) : path.lineTo(edge);
            }
            for (int i = kPoints; i >= 0; --i) path.lineTo(polar(at, inner, from + .32f + (part - .64f) * float(i) / float(kPoints)));
            path.close();
        }
        path.setFillType(SkPathFillType::kEvenOdd);
        for (int weight = 0; weight < 12; ++weight)
            screw(polar(at, radius * 1.05f, swing + (float(weight) + .5f) * kPi / 6.f), radius * .085f, swing + float(weight));
        metal(path.detach(), at, radius, gold_, 9.f);
        jewel(at, radius * .08f, gold_);
    }

    // The lever between the train and the balance, thrown over on every beat.
    void lever(SkPoint where, float toward, float size) {
        const SkPoint at = place(where);
        const float s = size * dial_;
        const auto spot = [&](float x, float y) {
            return SkPoint{at.x() + s * (x * std::cos(toward) - y * std::sin(toward)), at.y() + s * (x * std::sin(toward) + y * std::cos(toward))};
        };
        SkPathBuilder path;
        path.moveTo(spot(1.f, -.20f)).lineTo(spot(.80f, -.07f)).lineTo(spot(.80f, .07f)).lineTo(spot(1.f, .20f)).lineTo(spot(.72f, .20f))
            .lineTo(spot(.60f, .07f)).lineTo(spot(.15f, .12f)).lineTo(spot(-.12f, .62f)).lineTo(spot(-.50f, .74f)).lineTo(spot(-.34f, .52f))
            .lineTo(spot(-.16f, 0.f)).lineTo(spot(-.34f, -.52f)).lineTo(spot(-.50f, -.74f)).lineTo(spot(-.12f, -.62f)).lineTo(spot(.15f, -.12f))
            .lineTo(spot(.60f, -.07f)).lineTo(spot(.72f, -.20f)).close();
        metal(path.detach(), at, s, mix(steel_, kWhite, .2f), 6.f);
        jewel(at, s * .09f, gold_);
    }

private:
    // One repeat of the finish, drawn once: outlining hundreds of rounds for every frame is slow.
    static constexpr int kCell = 48, kRow = 42;
    static const sk_sp<SkImage>& rounds() {
        static const sk_sp<SkImage> tile = [] {
            const auto surface = SkSurfaces::Raster(SkImageInfo::MakeN32Premul(kCell, 2 * kRow));
            SkCanvas& canvas = *surface->getCanvas();
            canvas.clear(SK_ColorTRANSPARENT);
            SkPaint paint;
            paint.setAntiAlias(true);
            paint.setStyle(SkPaint::kStroke_Style);
            paint.setStrokeWidth(1.5f);
            paint.setColor4f(kWhite);
            for (int row = -1; row <= 3; ++row)
                for (int column = -1; column <= 2; ++column)
                    canvas.drawCircle((float(column) + (row & 1 ? .5f : 0.f)) * float(kCell), float(row * kRow), float(kCell) * .60f, paint);
            return surface->makeImageSnapshot()->withDefaultMipmaps();
        }();
        return tile;
    }

    SkCanvas& canvas_;
    SkPoint center_;
    float dial_, unit_;
    SkColor4f jewel_, gold_, steel_, dark_;
};

// A great ring round the clock, seen at a slant.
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
    const float dial = 322.f * unit * (1.f + .012f * beat.punch - .006f * beat.inhale);
    const float core = visualizer.cover ? .30f : .19f; // the hub, as a share of the dial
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

    if (visualizer.decor) {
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

    // The great rings behind the watch keep their slant; the solid lengths on them run on with the beat.
    const float notch = beat.turns * .30f, distance = 1500.f * unit;
    const std::array<Hoop, 3> hoops{{{1.24f * dial, 1.22f, .52f, notch * 1.1f}, {1.37f * dial, 1.32f, 2.62f, -notch * .8f},
                                     {1.50f * dial, 1.12f, 1.30f, notch * .6f}}};
    if (visualizer.decor) {
        for (std::size_t index = 0; index < hoops.size(); ++index) {
            const Hoop& hoop = hoops[index];
            const SkColor4f tint = index == 1 ? colors.a : colors.b;
            constexpr int kPoints = 120;
            const auto seen = [&](float angle, float size) {
                const SkPoint3 at = hoop.at(angle);
                const float near = 1.f / (1.f - size * at.z() / distance);
                return SkPoint{center.x() + at.x() * size * near, center.y() + at.y() * size * near};
            };
            SkPathBuilder fine, solid;
            for (const float size : {1.f, 1.045f}) {
                for (int i = 0; i <= kPoints; ++i) {
                    const SkPoint at = seen(float(i) / float(kPoints) * 2.f * kPi, size);
                    i > 0 ? fine.lineTo(at) : fine.moveTo(at);
                }
            }
            for (std::uint32_t length = 0; length < 5; ++length) {
                const float from = hoop.turn + (float(length) + .7f * hash01(length, 40u + std::uint32_t(index))) * 2.f * kPi / 5.f;
                const int cells = 3 + int(11.f * hash01(length, 50u + std::uint32_t(index)));
                for (int cell = 0; cell < cells; ++cell) {
                    const float a = from + float(cell) * .04f, b = a + .0405f;
                    solid.moveTo(seen(a, 1.f)).lineTo(seen(b, 1.f)).lineTo(seen(b, 1.045f)).lineTo(seen(a, 1.045f)).close();
                }
            }
            const float shown = alpha * .8f;
            strokeHot(canvas, fine.detach(), tint, (1.3f + 1.2f * beat.punch) * unit, shown * (.55f + .3f * beat.punch), .35f);
            fill.setBlendMode(SkBlendMode::kPlus);
            fill.setColor4f(withAlpha(mix(tint, kWhite, .25f + .35f * beat.punch), shown * (.55f + .45f * beat.punch)));
            canvas.drawPath(solid.detach(), fill);
        }
    }

    {
        const NoteMap notes(features, kRays, 50.f, 5200.f);
        const auto levels = notes.at(now, 2);

        // Now: rays all round the case, low notes at the bottom.
        {
            const float foot = dial + 30.f * unit, tall = 250.f * unit * std::min(visualizer.intensity, 1.3f);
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

        // The movement, in the dark until light falls on it.
        {
            SkPaint dark;
            dark.setAntiAlias(true);
            dark.setColor4f(withAlpha(shade(colors.bgOuter, .8f), alpha));
            canvas.drawCircle(center, dial, dark);
            const SkRect box = SkRect::MakeLTRB(center.x() - dial, center.y() - dial, center.x() + dial, center.y() + dial).makeOutset(2.f, 2.f);
            SkAutoCanvasRestore clipped(&canvas, true);
            canvas.clipPath(circle(center, dial), true);

            const float onward = 2.f * beat.turns + .7f * float(motionClock(tMs, frame, 3.f)); // in teeth
            const Wheel great{{0, 0}, 60, onward * 2.f * kPi / 60.f, 6, true};
            const Wheel left = driven(great, 32, 3.58f, 5, false), right = driven(great, 26, -.84f, 4, false), foot = driven(great, 20, 1.22f, 4, true);
            const Wheel leftTop = onArborOf(left, 16, 0, true), rightTop = onArborOf(right, 14, 0, true), footTop = onArborOf(foot, 12, 0, false);
            const Wheel over = driven(leftTop, 22, -.87f, 4, true), third = driven(rightTop, 30, 1.05f, 5, true), last = driven(footTop, 24, .10f, 5, false);
            const Wheel tiny = driven(over, 14, -.35f, 3, false), top = driven(tiny, 18, .05f, 5, true), side = driven(third, 20, 1.66f, 4, false);
            const SkPoint balance{-.455f, .465f}, lever{-.055f, .655f};
            const float beats = turns * float(beatsPerBar(features)), swing = std::sin(kPi * beats);

            canvas.saveLayer(box, nullptr);
            Movement movement(canvas, center, dial, unit, colors);
            movement.plate();
            for (const Wheel* wheel : {&great, &left, &right, &foot, &leftTop, &rightTop, &footTop, &over, &third, &last, &tiny, &top, &side}) movement.wheel(*wheel);
            movement.lever(lever, 2.93f + .16f * std::tanh(3.5f * swing), .17f);
            movement.bridge(left.at, over.at, .060f);
            movement.bridge(right.at, third.at, .060f);
            movement.bridge(foot.at, last.at, .050f);
            movement.balance(balance, .305f, 1.5f * swing);

            // The light itself.
            SkPaint keep;
            keep.setBlendMode(SkBlendMode::kDstIn);
            canvas.saveLayer(box, &keep);
            canvas.drawColor(withAlpha(kWhite, alpha * .055f));
            SkPaint light;
            light.setBlendMode(SkBlendMode::kPlus);
            const auto shine = [&](SkPoint at, float radius, float strength, float core_) {
                if (strength < .01f) return;
                const float lit = alpha * std::min(strength, 1.f);
                light.setShader(radial(at, radius, {withAlpha(kWhite, lit), withAlpha(kWhite, lit * .75f), withAlpha(kWhite, 0.f)}, {0.f, core_, 1.f}));
                canvas.drawCircle(at, radius, light);
            };
            const int parts = beatsPerBar(features) * visualizer.beatDivision;
            const auto struck = strikes(features, parts, visualizer.beatDivision, seconds);
            for (auto one = struck.rbegin(); one != struck.rend() && seconds - one->seconds < 1.6f; ++one) {
                const float since = seconds - one->seconds;
                const float strength = std::min(since / .03f, 1.f) * std::exp(-since / (one->bar ? .30f : .36f)) * (.5f + .5f * beat.energy);
                // Half a part on, so the light falls where the hand is about to pass.
                const float toward = (one->target - std::floor(one->target) + .5f / float(parts)) * 2.f * kPi - kPi * .5f;
                if (one->bar) shine(center, dial * (1.15f + .3f * since), strength * .75f, .55f);
                shine(polar(center, dial * .60f, toward), dial * .58f, 1.25f * strength * (one->beat ? 1.f : .55f), .45f);
            }
            const std::array<const Wheel*, 9> voices{&great, &left, &third, &right, &last, &over, &side, &top, &tiny}; // low to high
            for (std::size_t voice = 0; voice < voices.size(); ++voice) {
                float level = 0.f;
                for (std::size_t band = voice * kRays / voices.size(); band < (voice + 1) * kRays / voices.size(); ++band) level = std::max(level, levels[band]);
                const float strength = level < .25f ? 0.f : .55f * std::min((level - .25f) / .6f, 1.f);
                shine(movement.place(voices[voice]->at), voices[voice]->radius() * dial * 1.12f, strength, .82f);
            }
            canvas.restore();
            canvas.restore();
            // Depth: the case shades the edge of what lies below it.
            SkPaint rim;
            rim.setShader(radial(center, dial, {withAlpha(shade(colors.bgOuter, .3f), 0.f), withAlpha(shade(colors.bgOuter, .3f), 0.f),
                                                withAlpha(shade(colors.bgOuter, .3f), alpha * .75f)}, {0.f, .82f, 1.f}));
            canvas.drawCircle(center, dial, rim);
        }

        // The case. Every beat throws a copy of its edge towards the viewer.
        forEachRecentBeat(features, now, .9f, [&](const VisualizerBeat& hit, int) {
            const float x = (seconds - hit.seconds) / .9f, out = 1.f - std::pow(1.f - x, 2.4f);
            strokeHot(canvas, circle(center, dial * (1.f + (hit.bar ? 1.15f : .75f) * out)), hit.bar ? colors.a : colors.b,
                      ((hit.bar ? 5.f : 3.f) * (1.f - x) + 1.f) * unit,
                      alpha * hit.strength * std::pow(1.f - x, 1.7f) * (.3f + .6f * beat.energy) * (hit.bar ? 1.f : .7f), .5f);
        });
        {
            SkPathBuilder ring;
            ring.addCircle(center.x(), center.y(), dial + 20.f * unit);
            ring.addCircle(center.x(), center.y(), dial);
            ring.setFillType(SkPathFillType::kEvenOdd);
            SkPaint metal;
            metal.setAntiAlias(true);
            metal.setShader(turned(center, shade(mix(colors.b, SkColor4f{.62f, .66f, .72f, 1.f}, .6f), .55f), alpha));
            canvas.drawPath(ring.detach(), metal);
        }
        strokeHot(canvas, circle(center, dial), colors.b, (2.6f + 4.f * beat.punch) * unit, alpha * (.7f + .3f * beat.punch), .7f);
        strokeHot(canvas, circle(center, dial + 20.f * unit), colors.b, 1.3f * unit, alpha * .6f, .3f);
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
            dark.setColor4f(withAlpha(colors.bgOuter, alpha * .85f));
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

        // The bearing the hands turn in: balls rolling between two races, and a cut stone in the middle
        // that lights up with the bass.
        {
            const float inner = hub * (visualizer.cover ? .80f : .62f), track = (inner + hub) * .5f, ball = (hub - inner) * .36f;
            float bass = 0.f;
            for (std::size_t band = 0; band < 8; ++band) bass = std::max(bass, std::min(levels[band], 1.f));
            SkPaint metal;
            metal.setAntiAlias(true);
            metal.setColor4f(withAlpha(shade(colors.bgOuter, .6f), alpha));
            canvas.drawCircle(center, hub, metal);
            const SkColor4f race = mix(colors.a, kWhite, .2f);
            const auto ring = [&](float from, float to) {
                SkPathBuilder path;
                path.addCircle(center.x(), center.y(), to);
                path.addCircle(center.x(), center.y(), from);
                path.setFillType(SkPathFillType::kEvenOdd);
                metal.setShader(turned(center, race, alpha));
                canvas.drawPath(path.detach(), metal);
            };
            ring(hub * .93f, hub * 1.06f);
            ring(inner * .90f, inner * 1.03f);
            const int balls = std::max(int(2.f * kPi * track / (ball * 2.9f)), 6);
            for (int i = 0; i < balls; ++i) {
                const SkPoint at = polar(center, track, notch * 1.4f + float(motionClock(tMs, frame, 1.5f)) * .12f + float(i) * 2.f * kPi / float(balls));
                metal.setShader(radial({at.x() - ball * .3f, at.y() - ball * .35f}, ball * 1.35f,
                                       {withAlpha(kWhite, alpha), withAlpha(mix(colors.b, kWhite, .35f), alpha), withAlpha(shade(colors.b, .18f), alpha)},
                                       {0.f, .35f, 1.f}));
                canvas.drawCircle(at, ball, metal);
            }
            metal.setShader(nullptr);
            strokeHot(canvas, circle(center, hub * 1.06f), colors.a, (1.6f + 2.f * beat.punch) * unit, alpha * .9f, .6f);
            if (!visualizer.cover) {
                // The stone: a table within eight facets, each catching the light by its slope.
                const float edge = inner * .86f, table = edge * .52f, glow = .25f + .75f * std::max(bass * .8f, beat.punch);
                constexpr int kFacets = 8;
                for (int facet = 0; facet < kFacets; ++facet) {
                    const float a = (float(facet) - .5f) * 2.f * kPi / kFacets, b = a + 2.f * kPi / kFacets, middle = (a + b) * .5f;
                    const float facing = .5f + .5f * std::cos(middle + kPi * .72f);
                    for (const bool upper : {true, false}) {
                        SkPathBuilder path;
                        if (upper) path.moveTo(polar(center, table, a)).lineTo(polar(center, edge, middle)).lineTo(polar(center, table, b)).close();
                        else path.moveTo(polar(center, table, b)).lineTo(polar(center, edge, middle)).lineTo(polar(center, edge, middle + 2.f * kPi / kFacets)).close();
                        const float lit = (upper ? .22f : .10f) + .75f * facing * facing;
                        metal.setColor4f(withAlpha(mix(shade(colors.a, lit * (.45f + .55f * glow)), kWhite, .5f * facing * facing * glow), alpha));
                        canvas.drawPath(path.detach(), metal);
                    }
                }
                SkPathBuilder top;
                for (int corner = 0; corner < kFacets; ++corner) {
                    const SkPoint at = polar(center, table, (float(corner) - .5f) * 2.f * kPi / kFacets);
                    corner == 0 ? top.moveTo(at) : top.lineTo(at);
                }
                top.close();
                metal.setShader(linear({center.x() - table, center.y() - table}, {center.x() + table, center.y() + table},
                                       {withAlpha(mix(colors.a, kWhite, .35f + .5f * glow), alpha), withAlpha(shade(colors.a, .35f + .45f * glow), alpha)}, {0.f, 1.f}));
                canvas.drawPath(top.detach(), metal);
                fill.setShader(radial(center, hub * 1.5f, {withAlpha(colors.a, alpha * .55f * beat.punch), withAlpha(colors.a, alpha * .22f * beat.punch),
                                                           withAlpha(colors.a, 0.f)}, {0.f, .5f, 1.f}));
                canvas.drawCircle(center, hub * 1.5f, fill);
                fill.setShader(nullptr);
            }
        }
    }
    bloom.finish();
    if (visualizer.cover) drawCover(canvas, visualizer, center, dial * core * .74f, alpha);
}

} // namespace subtitle::skia::viz
