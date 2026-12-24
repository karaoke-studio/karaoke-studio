// The watch's movement in neon.
#include "visualizer_clock_movement.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkSurface.h"
#include "include/effects/SkGradient.h"

#include <algorithm>
#include <array>

namespace subtitle::skia::viz {
namespace {

const SkColor4f kWhite{1, 1, 1, 1};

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
class NeonMovement final : public ClockMovement {
public:
    NeonMovement(SkCanvas& canvas, SkPoint center, float dial, float unit, const PulsePalette& colors)
        : ClockMovement(canvas, center, dial, unit, colors), tint_(colors.b), dark_(shade(colors.bgOuter, .8f)) {}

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

    void pivot(SkPoint at, float radius, SkColor4f color) {
        const SkPath rim = circle(at, radius);
        glass(rim, color);
        tube(rim, color, 1.8f);
        SkPaint dot;
        dot.setAntiAlias(true);
        dot.setColor4f(mix(color, kWhite, .8f));
        canvas_.drawCircle(at, radius * .34f, dot);
    }

    void wheel(const Wheel& wheel) override {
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
        pivot(at, std::max(radius * .15f, 6.f * unit_), color);
    }

    // The floor: a net of hexagons.
    void plate() override {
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
    void bridge(SkPoint from, SkPoint to, float half) override {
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
        pivot(a, wide * .42f, color);
        pivot(b, wide * .42f, color);
    }

    // Swings to and fro: a hoop set with points, a triangle for its spokes.
    void balance(SkPoint where, float size, float swing) override {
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
        pivot(at, radius * .11f, color);
    }

    // The lever between the train and the balance, thrown over on every beat.
    void lever(SkPoint where, float toward, float size) override {
        const SkPoint at = place(where);
        const float s = size * dial_;
        const auto spot = [&](float x, float y) {
            return SkPoint{at.x() + s * (x * std::cos(toward) - y * std::sin(toward)), at.y() + s * (x * std::sin(toward) + y * std::cos(toward))};
        };
        prism({spot(1.f, -.24f), spot(.78f, 0.f), spot(1.f, .24f), spot(.66f, .16f), spot(.10f, .16f), spot(-.40f, .74f), spot(-.18f, 0.f),
               spot(-.40f, -.74f), spot(.10f, -.16f), spot(.66f, -.16f)}, tint_, 2.2f, .05f);
        pivot(at, s * .10f, tint_);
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

    void rim(const SkPath& ring, float punch, float alpha) override {
        SkPaint glass;
        glass.setAntiAlias(true);
        glass.setColor4f(withAlpha(mix(dark_, colors_.b, .16f + .10f * punch), alpha * .92f));
        canvas_.drawPath(ring, glass);
    }

    // Rhombs running round between two rings, and in the middle a crystal that turns on with the beat
    // and fills with light from the bass.
    void bearing(float hub, bool open, const Pulse& pulse, float alpha) override {
        const float inner = hub * (open ? .80f : .64f), track = (inner + hub) * .5f, half = (hub - inner) * .40f;
        SkPaint dark;
        dark.setAntiAlias(true);
        dark.setColor4f(withAlpha(shade(colors_.bgOuter, .7f), alpha));
        canvas_.drawCircle(center_, hub, dark);
        strokeHot(canvas_, circle(center_, hub), colors_.a, (4.f + 2.5f * pulse.punch) * unit_, alpha, .8f);
        strokeHot(canvas_, circle(center_, inner), colors_.b, (3.f + 1.5f * pulse.punch) * unit_, alpha * .95f, .8f);
        const int stones = std::max(int(2.f * kPi * track / (half * 3.1f)), 6);
        SkPathBuilder rhombs;
        for (int i = 0; i < stones; ++i) {
            const float at = pulse.notch * 1.4f + pulse.roll + float(i) * 2.f * kPi / float(stones);
            rhombs.addPath(polygon(polar(center_, track, at), half, 4, at));
        }
        strokeHot(canvas_, rhombs.detach(), colors_.b, 2.4f * unit_, alpha * .95f, .75f);
        if (!open) {
            const float glow = std::min(.25f + .75f * std::max(pulse.bass * .8f, pulse.punch), 1.f);
            const SkRect box = SkRect::MakeLTRB(center_.x() - inner, center_.y() - inner, center_.x() + inner, center_.y() + inner);
            SkPaint whole;
            whole.setAlphaf(alpha);
            whole.setBlendMode(SkBlendMode::kPlus);
            canvas_.saveLayer(box, &whole);
            crystal(center_, inner * (.78f + .10f * pulse.punch), pulse.notch * 1.9f + pulse.seconds * .25f, .45f + pulse.notch * .7f, colors_.a, glow);
            canvas_.restore();
            SkPaint fill;
            fill.setAntiAlias(true);
            fill.setBlendMode(SkBlendMode::kPlus);
            fill.setShader(radial(center_, hub * 1.5f, {withAlpha(colors_.a, alpha * .133f * pulse.punch), withAlpha(colors_.a, alpha * .0532f * pulse.punch),
                                                       withAlpha(colors_.a, 0.f)}, {0.f, .5f, 1.f}));
            canvas_.drawCircle(center_, hub * 1.5f, fill);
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

    SkColor4f tint_, dark_; // one colour for all of it: the shapes tell the parts apart
};
} // namespace

std::unique_ptr<ClockMovement> neonMovement(SkCanvas& canvas, SkPoint center, float dial, float unit, const PulsePalette& colors) {
    return std::make_unique<NeonMovement>(canvas, center, dial, unit, colors);
}

} // namespace subtitle::skia::viz
