// Preset "star_clock": not modelled on a template. A watch that measures the song. It has no marks
// and no figures, faces the viewer and stays put; what moves is inside it. The movement lies in the
// dark behind the hands, all of it dark glass edged with neon tubes: a train of wheels that really
// mesh, a balance swinging once a beat, a crystal in the middle. Every beat throws light
// on the part of it whose turn it is, clockwise round the bar and the whole of it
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

struct Wheel {
    SkPoint at{0, 0}; // from the middle of the dial, which is 1 wide
    int teeth = 0;
    float turn = 0;
    int sides = 5; // of the stump set on it, 0 for none
    float radius() const { return float(teeth) * .0174f; }
};
// The wheel that `driver` turns, standing in the direction `toward` from it.
Wheel driven(const Wheel& driver, int teeth, float toward, int sides) {
    Wheel wheel{{0, 0}, teeth, 0.f, sides};
    wheel.at = polar(driver.at, driver.radius() + wheel.radius(), toward);
    // A tooth of one stands in a gap of the other where they meet.
    wheel.turn = toward + kPi + kPi / float(teeth) - (driver.turn - toward) * float(driver.teeth) / float(teeth);
    return wheel;
}
// A smaller or larger one on the same arbor.
Wheel onArborOf(const Wheel& below, int teeth, int sides) { return {below.at, teeth, below.turn, sides}; }

SkPath polygon(SkPoint center, float radius, int sides, float turn) {
    SkPathBuilder path;
    for (int corner = 0; corner < sides; ++corner) {
        const SkPoint at = polar(center, radius, turn + float(corner) * 2.f * kPi / float(sides));
        corner == 0 ? path.moveTo(at) : path.lineTo(at);
    }
    path.close();
    return path.detach();
}

// The inside of the watch, drawn as if fully lit: solids of dark glass whose edges are neon tubes.
// They stand on a floor some way below their faces, and as one looks straight down the middle, every
// lower edge lies a little nearer to it.
class Movement {
public:
    Movement(SkCanvas& canvas, SkPoint center, float dial, float unit, const PulsePalette& colors)
        : canvas_(canvas), center_(center), dial_(dial), unit_(unit),
          tint_(colors.b), dark_(shade(colors.bgOuter, .8f)) {}

    SkPoint place(SkPoint at) const { return {center_.x() + at.x() * dial_, center_.y() + at.y() * dial_}; }

    // A tube: its glow close about it, its colour, and an almost white core.
    void tube(const SkPath& path, SkColor4f color, float width, float strength = 1.f) {
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setStyle(SkPaint::kStroke_Style);
        paint.setStrokeJoin(SkPaint::kRound_Join);
        paint.setStrokeCap(SkPaint::kRound_Cap);
        paint.setBlendMode(SkBlendMode::kPlus);
        const auto pass = [&](float wide, SkColor4f tone, float alpha) {
            paint.setStrokeWidth(width * wide * unit_);
            paint.setColor4f(withAlpha(tone, alpha * strength));
            canvas_.drawPath(path, paint);
        };
        if (strength > .5f) {
            pass(4.6f, color, .10f);
            pass(2.7f, color, .22f);
        }
        pass(1.35f, color, .85f);
        pass(.62f, mix(color, kWhite, .82f), .95f);
    }

    void glass(const SkPath& path, SkColor4f color) {
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setColor4f(mix(dark_, color, .03f));
        canvas_.drawPath(path, paint);
    }

    // A flat face of a solid, lit from the upper left by how far it leans that way.
    void facet(std::initializer_list<SkPoint> corners, SkVector leaning, SkColor4f color, float bright) {
        const float lit = std::max((-.6f * leaning.x() - .8f * leaning.y()), 0.f);
        SkPathBuilder path;
        for (const SkPoint& corner : corners) path.isEmpty() ? path.moveTo(corner) : path.lineTo(corner);
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setColor4f(mix(dark_, mix(color, kWhite, .25f * lit), bright * (.10f + .90f * lit * lit)));
        canvas_.drawPath(path.close().detach(), paint);
    }

    // A prism on `corners`: the walls one sees past its face down to its foot, then the face.
    void prism(const std::vector<SkPoint>& corners, SkColor4f color, float width, float deep) {
        const auto below = [&](SkPoint at) { return center_ + (at - center_) * (1.f - deep); };
        SkPathBuilder face, walls, foot;
        for (std::size_t i = 0; i < corners.size(); ++i) {
            const SkPoint a = corners[i], b = corners[(i + 1) % corners.size()];
            i == 0 ? face.moveTo(a) : face.lineTo(a);
            walls.moveTo(a).lineTo(b).lineTo(below(b)).lineTo(below(a)).close();
            foot.moveTo(below(a)).lineTo(below(b));
        }
        const SkPath sides = walls.detach(), top = face.close().detach();
        SkPaint wall;
        wall.setAntiAlias(true);
        // What lies underneath ends a little way off, which keeps the outlines apart.
        wall.setColor4f(withAlpha(dark_, .88f));
        wall.setStyle(SkPaint::kStroke_Style);
        wall.setStrokeJoin(SkPaint::kRound_Join);
        wall.setStrokeWidth(11.f * unit_);
        canvas_.drawPath(top, wall);
        canvas_.drawPath(sides, wall);
        wall.setStyle(SkPaint::kFill_Style);
        wall.setColor4f(mix(dark_, color, .24f));
        canvas_.drawPath(sides, wall);
        tube(foot.detach(), color, width * .5f, .45f);
        glass(top, color);
        tube(top, color, width);
    }

    // Set on a face: a many-sided stump, whose facets catch the light in turn as it goes round.
    void stump(SkPoint at, float radius, float top, int sides, float turn, SkColor4f color, float bright) {
        const float part = 2.f * kPi / float(sides);
        SkPathBuilder ribs;
        for (int side = 0; side < sides; ++side) {
            const float from = turn + float(side) * part, middle = from + part * .5f;
            facet({polar(at, radius, from), polar(at, radius, from + part), polar(at, top, from + part), polar(at, top, from)},
                  {std::cos(middle), std::sin(middle)}, color, bright);
            ribs.moveTo(polar(at, radius, from)).lineTo(polar(at, top, from));
        }
        glass(polygon(at, top, sides, turn), color);
        tube(ribs.detach(), color, 1.2f, .5f);
        tube(polygon(at, top, sides, turn), color, 1.5f, .8f);
        tube(polygon(at, radius, sides, turn), color, 1.9f, .95f);
    }

    void bearing(SkPoint at, float radius, SkColor4f color) {
        const SkPath rim = circle(at, radius);
        glass(rim, color);
        tube(rim, color, 1.8f);
        SkPaint dot;
        dot.setAntiAlias(true);
        dot.setColor4f(mix(color, kWhite, .8f));
        canvas_.drawCircle(at, radius * .34f, dot);
    }

    void wheel(const Wheel& wheel) {
        const SkPoint at = place(wheel.at);
        const float radius = wheel.radius() * dial_, depth = .0165f * dial_, pitch = 2.f * kPi / float(wheel.teeth);
        const SkColor4f color = tint_;
        std::vector<SkPoint> corners;
        corners.reserve(std::size_t(wheel.teeth) * 4);
        for (int tooth = 0; tooth < wheel.teeth; ++tooth) {
            const float middle = wheel.turn + float(tooth) * pitch;
            corners.push_back(polar(at, radius + depth, middle - pitch * .14f));
            corners.push_back(polar(at, radius + depth, middle + pitch * .14f));
            corners.push_back(polar(at, radius - depth, middle + pitch * .26f));
            corners.push_back(polar(at, radius - depth, middle + pitch * .74f));
        }
        prism(corners, color, 2.6f, .085f);

        if (wheel.sides == 0) return; // mostly hidden by the one on its arbor
        const bool large = radius > .24f * dial_;
        stump(at, radius * .76f, radius * (large ? .52f : .38f), wheel.sides, wheel.turn, color, .62f);
        if (large) {
            const float part = kPi / float(wheel.sides), way = radius * .845f;
            const SkRect ring = SkRect::MakeLTRB(at.x() - way, at.y() - way, at.x() + way, at.y() + way);
            SkPathBuilder dashes;
            for (int dash = 0; dash < wheel.sides * 2; ++dash)
                dashes.addArc(ring, (wheel.turn + (float(dash) + .2f) * part) * 180.f / kPi, part * .6f * 180.f / kPi);
            tube(dashes.detach(), color, 1.3f, .5f);
        }
        bearing(at, std::max(radius * .15f, 6.f * unit_), color);
    }

    // The floor: a net of hexagons.
    void plate() {
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setShader(radial(center_, dial_, {mix(dark_, tint_, .10f), mix(dark_, tint_, .05f), dark_}, {0.f, .6f, 1.f}));
        canvas_.drawCircle(center_, dial_, paint);
        const float scale = .105f * dial_ / float(kCell);
        SkMatrix local = SkMatrix::Scale(scale, scale);
        local.postTranslate(center_.x(), center_.y());
        paint.setShader(SkShaders::Blend(SkBlendMode::kDstIn, SkShaders::Color(withAlpha(tint_, .30f), nullptr),
                                         net()->makeShader(SkTileMode::kRepeat, SkTileMode::kRepeat, SkSamplingOptions(SkFilterMode::kLinear, SkMipmapMode::kLinear), &local)));
        canvas_.drawCircle(center_, dial_, paint);
    }

    // A plate carrying the bearings of two arbors: a long hexagon.
    void bridge(SkPoint from, SkPoint to, float half) {
        const SkPoint a = place(from), b = place(to);
        const SkColor4f color = tint_;
        const float length = SkPoint::Distance(a, b), wide = half * dial_;
        const SkVector along = (b - a) * (1.f / std::max(length, 1.f)), side{-along.y(), along.x()};
        const auto spot = [&](float x, float y) { return a + along * x + side * y; };
        prism({spot(-wide * 1.35f, 0), spot(-wide * .55f, -wide), spot(length + wide * .55f, -wide), spot(length + wide * 1.35f, 0),
               spot(length + wide * .55f, wide), spot(-wide * .55f, wide)}, color, 2.2f, -.05f); // above the wheels
        SkPathBuilder lines;
        for (const float y : {-.42f, .42f}) lines.moveTo(spot(wide * .95f, y * wide)).lineTo(spot(length - wide * .95f, y * wide));
        tube(lines.detach(), color, 1.2f, .5f);
        bearing(a, wide * .42f, color);
        bearing(b, wide * .42f, color);
    }

    // Swings to and fro: a hoop set with points, a triangle for its spokes.
    void balance(SkPoint where, float size, float swing) {
        const SkPoint at = place(where);
        const SkColor4f color = tint_;
        const float radius = size * dial_;
        constexpr int kPoints = 12;
        std::vector<SkPoint> crown;
        for (int point = 0; point < kPoints; ++point) {
            const float middle = swing + float(point) * 2.f * kPi / kPoints;
            crown.push_back(polar(at, radius * 1.13f, middle));
            crown.push_back(polar(at, radius * .97f, middle + .13f));
            crown.push_back(polar(at, radius * .97f, middle + 2.f * kPi / kPoints - .13f));
        }
        prism(crown, color, 2.4f, .085f);
        tube(circle(at, radius * .86f), color, 1.8f, .9f);
        stump(at, radius * .86f, radius * .36f, 3, swing, color, .62f);
        bearing(at, radius * .11f, color);
    }

    // The lever between the train and the balance, thrown over on every beat.
    void lever(SkPoint where, float toward, float size) {
        const SkPoint at = place(where);
        const float s = size * dial_;
        const auto spot = [&](float x, float y) {
            return SkPoint{at.x() + s * (x * std::cos(toward) - y * std::sin(toward)), at.y() + s * (x * std::sin(toward) + y * std::cos(toward))};
        };
        prism({spot(1.f, -.24f), spot(.78f, 0.f), spot(1.f, .24f), spot(.66f, .16f), spot(.10f, .16f), spot(-.40f, .74f), spot(-.18f, 0.f),
               spot(-.40f, -.74f), spot(.10f, -.16f), spot(.66f, -.16f)}, tint_, 2.2f, .05f);
        bearing(at, s * .10f, tint_);
    }

    // A crystal of twenty faces turning in space, brighter towards the viewer.
    void crystal(SkPoint at, float radius, float yaw, float pitch, SkColor4f color, float glow) {
        static const auto solid = [] {
            struct { std::vector<SkPoint3> corners; std::vector<std::array<int, 3>> faces; } out;
            const float g = (1.f + std::sqrt(5.f)) * .5f, unit = 1.f / std::sqrt(1.f + g * g);
            for (const float x : {-1.f, 1.f})
                for (const float y : {-g, g}) {
                    out.corners.push_back({0, x * unit, y * unit});
                    out.corners.push_back({x * unit, y * unit, 0});
                    out.corners.push_back({y * unit, 0, x * unit});
                }
            const auto joined = [&](int a, int b) {
                const SkPoint3 d = out.corners[std::size_t(a)] - out.corners[std::size_t(b)];
                return d.length() < 2.1f * unit;
            };
            for (int a = 0; a < 12; ++a)
                for (int b = a + 1; b < 12; ++b)
                    for (int c = b + 1; c < 12; ++c)
                        if (joined(a, b) && joined(b, c) && joined(a, c)) out.faces.push_back({a, b, c});
            return out;
        }();
        std::array<SkPoint3, 12> seen;
        for (std::size_t i = 0; i < seen.size(); ++i) {
            const SkPoint3 p = solid.corners[i];
            const float x = p.x() * std::cos(yaw) + p.z() * std::sin(yaw), z = p.z() * std::cos(yaw) - p.x() * std::sin(yaw);
            seen[i] = {x, p.y() * std::cos(pitch) - z * std::sin(pitch), p.y() * std::sin(pitch) + z * std::cos(pitch)};
        }
        SkPaint face;
        face.setAntiAlias(true);
        face.setBlendMode(SkBlendMode::kPlus);
        for (const bool front : {false, true}) {
            SkPathBuilder edges;
            for (const auto& corner : solid.faces) {
                const SkPoint3 &a = seen[std::size_t(corner[0])], &b = seen[std::size_t(corner[1])], &c = seen[std::size_t(corner[2])];
                const float toward = (a.z() + b.z() + c.z()) / 2.4f; // out of the picture: 1 for a face seen square on
                if ((toward > 0.f) != front) continue;
                const auto flat = [&](const SkPoint3& p) { return SkPoint{at.x() + p.x() * radius, at.y() + p.y() * radius}; };
                SkPathBuilder one;
                one.moveTo(flat(a)).lineTo(flat(b)).lineTo(flat(c)).close();
                const SkPath path = one.detach();
                edges.addPath(path);
                if (!front) continue;
                face.setColor4f(withAlpha(mix(color, kWhite, .5f * glow * toward), (.10f + .55f * glow) * toward * toward));
                canvas_.drawPath(path, face);
            }
            tube(edges.detach(), color, front ? 1.7f : 1.f, front ? .8f : .28f);
        }
    }

private:
    // One repeat of the net, drawn once: outlining hundreds of cells for every frame is slow.
    static constexpr int kCell = 56, kRise = 97;
    static const sk_sp<SkImage>& net() {
        static const sk_sp<SkImage> tile = [] {
            const auto surface = SkSurfaces::Raster(SkImageInfo::MakeN32Premul(kCell, kRise));
            SkCanvas& canvas = *surface->getCanvas();
            canvas.clear(SK_ColorTRANSPARENT);
            SkPaint paint;
            paint.setAntiAlias(true);
            paint.setStyle(SkPaint::kStroke_Style);
            paint.setStrokeWidth(1.6f);
            paint.setColor4f(kWhite);
            for (int row = 0; row <= 2; ++row)
                for (int column = 0; column <= 1; ++column)
                    canvas.drawPath(polygon({(float(column) + (row & 1 ? .5f : 0.f)) * float(kCell), float(row) * float(kRise) * .5f},
                                            float(kRise) / 3.f, 6, kPi * .5f), paint);
            return surface->makeImageSnapshot()->withDefaultMipmaps();
        }();
        return tile;
    }

    SkCanvas& canvas_;
    SkPoint center_;
    float dial_, unit_;
    SkColor4f tint_, dark_; // one colour for all of it: the shapes tell the parts apart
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

            const float onward = beat.turns + .35f * float(motionClock(tMs, frame, 3.f)); // in teeth
            const Wheel great{{0, 0}, 30, onward * 2.f * kPi / 30.f, 6};
            const Wheel left = driven(great, 16, 3.58f, 0), right = driven(great, 13, -.84f, 0), foot = driven(great, 10, 1.22f, 0);
            const Wheel leftTop = onArborOf(left, 8, 3), rightTop = onArborOf(right, 7, 3), footTop = onArborOf(foot, 6, 3);
            const Wheel over = driven(leftTop, 11, -.87f, 4), third = driven(rightTop, 15, 1.05f, 5), last = driven(footTop, 12, .10f, 5);
            const Wheel tiny = driven(over, 7, -.35f, 3), top = driven(tiny, 9, .05f, 4), side = driven(third, 10, 1.66f, 4);
            const SkPoint balance{-.455f, .465f}, lever{-.055f, .655f};
            const float beats = turns * float(beatsPerBar(features)), swing = std::sin(kPi * beats);

            canvas.saveLayer(box, nullptr);
            Movement movement(canvas, center, dial, unit, colors);
            movement.plate();
            for (const Wheel* wheel : {&great, &left, &right, &foot, &leftTop, &rightTop, &footTop, &over, &third, &last, &tiny, &top, &side}) movement.wheel(*wheel);
            movement.lever(lever, 2.93f + .16f * std::tanh(3.5f * swing), .17f);
            movement.balance(balance, .285f, 1.5f * swing);
            movement.bridge(left.at, over.at, .052f);
            movement.bridge(right.at, third.at, .052f);
            movement.bridge(foot.at, last.at, .044f);

            // The light itself.
            SkPaint keep;
            keep.setBlendMode(SkBlendMode::kDstIn);
            canvas.saveLayer(box, &keep);
            canvas.drawColor(withAlpha(kWhite, alpha * .07f));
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
            SkPaint glass;
            glass.setAntiAlias(true);
            glass.setColor4f(withAlpha(mix(shade(colors.bgOuter, .8f), colors.b, .16f + .10f * beat.punch), alpha * .92f));
            canvas.drawPath(ring.detach(), glass);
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

        // The bearing the hands turn in: rhombs running round between two rings, and in the middle a
        // crystal that turns on with the beat and fills with light from the bass.
        {
            const float inner = hub * (visualizer.cover ? .80f : .64f), track = (inner + hub) * .5f, half = (hub - inner) * .40f;
            float bass = 0.f;
            for (std::size_t band = 0; band < 8; ++band) bass = std::max(bass, std::min(levels[band], 1.f));
            SkPaint dark;
            dark.setAntiAlias(true);
            dark.setColor4f(withAlpha(shade(colors.bgOuter, .7f), alpha));
            canvas.drawCircle(center, hub, dark);
            strokeHot(canvas, circle(center, hub), colors.a, (4.f + 2.5f * beat.punch) * unit, alpha, .8f);
            strokeHot(canvas, circle(center, inner), colors.b, (3.f + 1.5f * beat.punch) * unit, alpha * .95f, .8f);
            const int stones = std::max(int(2.f * kPi * track / (half * 3.1f)), 6);
            SkPathBuilder rhombs;
            for (int i = 0; i < stones; ++i) {
                const float at = notch * 1.4f + float(motionClock(tMs, frame, 1.5f)) * .12f + float(i) * 2.f * kPi / float(stones);
                rhombs.addPath(polygon(polar(center, track, at), half, 4, at));
            }
            strokeHot(canvas, rhombs.detach(), colors.b, 2.4f * unit, alpha * .95f, .75f);
            if (!visualizer.cover) {
                const float glow = std::min(.25f + .75f * std::max(bass * .8f, beat.punch), 1.f);
                const SkRect box = SkRect::MakeLTRB(center.x() - inner, center.y() - inner, center.x() + inner, center.y() + inner);
                SkPaint whole;
                whole.setAlphaf(alpha);
                whole.setBlendMode(SkBlendMode::kPlus);
                canvas.saveLayer(box, &whole);
                Movement(canvas, center, dial, unit, colors)
                    .crystal(center, inner * (.78f + .10f * beat.punch), notch * 1.9f + seconds * .25f, .45f + notch * .7f, colors.a, glow);
                canvas.restore();
                fill.setShader(radial(center, hub * 1.5f, {withAlpha(colors.a, alpha * .50f * beat.punch), withAlpha(colors.a, alpha * .20f * beat.punch),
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
