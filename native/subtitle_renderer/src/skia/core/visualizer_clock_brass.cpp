// The watch's movement in turned metal: brass and steel wheels, jewelled bearings, a cut stone.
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

// Turned metal: the light stays where it is while the wheel goes round under it.
sk_sp<SkShader> turned(SkPoint center, SkColor4f metal, float alpha) {
    const SkColor4f low = withAlpha(shade(metal, .13f), alpha), middle = withAlpha(shade(metal, .34f), alpha),
                    high = withAlpha(mix(shade(metal, .88f), kWhite, .16f), alpha);
    const std::vector<SkColor4f> colors{middle, low, middle, high, middle, low, middle, low, high, low, middle};
    const std::vector<float> stops{0.f, .10f, .20f, .27f, .35f, .45f, .52f, .60f, .70f, .80f, 1.f};
    return SkShaders::SweepGradient(center, SkGradient({colors, stops, SkTileMode::kClamp}, {}), nullptr);
}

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
    if (wheel.sides > 0) {
        const float outer = radius * .80f, inner = radius * .30f, part = 2.f * kPi / float(wheel.sides), arm = radius * .055f;
        for (int window = 0; window < wheel.sides; ++window) {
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

class BrassMovement final : public ClockMovement {
public:
    BrassMovement(SkCanvas& canvas, SkPoint center, float dial, float unit, const PulsePalette& colors)
        : ClockMovement(canvas, center, dial, unit, colors), jewel_(mix(colors.b, colors.a, .15f)),
          gold_(mix(colors.a, kWhite, .18f)), steel_(mix(mix(colors.b, kWhite, .35f), SkColor4f{.62f, .66f, .72f, 1.f}, .45f)),
          dark_(colors.bgOuter) {}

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

    void wheel(const Wheel& wheel) override {
        const SkPoint at = place(wheel.at);
        const float radius = wheel.radius() * dial_;
        const SkColor4f tint = wheel.warm ? gold_ : steel_;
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
    void plate() override {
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
    void bridge(SkPoint from, SkPoint to, float half) override {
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
    void balance(SkPoint where, float size, float swing) override {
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
    void lever(SkPoint where, float toward, float size) override {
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

    void rim(const SkPath& ring, float, float alpha) override {
        SkPaint metal;
        metal.setAntiAlias(true);
        metal.setShader(turned(center_, shade(mix(colors_.b, SkColor4f{.62f, .66f, .72f, 1.f}, .6f), .55f), alpha));
        canvas_.drawPath(ring, metal);
    }

    // Balls rolling between two races, and a cut stone in the middle that lights up with the bass.
    void bearing(float hub, bool open, const Pulse& pulse, float alpha) override {
        const float inner = hub * (open ? .80f : .62f), track = (inner + hub) * .5f, ball = (hub - inner) * .36f;
        SkPaint metal;
        metal.setAntiAlias(true);
        metal.setColor4f(withAlpha(shade(colors_.bgOuter, .6f), alpha));
        canvas_.drawCircle(center_, hub, metal);
        const SkColor4f race = mix(colors_.a, kWhite, .2f);
        const auto ring = [&](float from, float to) {
            SkPathBuilder path;
            path.addCircle(center_.x(), center_.y(), to);
            path.addCircle(center_.x(), center_.y(), from);
            path.setFillType(SkPathFillType::kEvenOdd);
            metal.setShader(turned(center_, race, alpha));
            canvas_.drawPath(path.detach(), metal);
        };
        ring(hub * .93f, hub * 1.06f);
        ring(inner * .90f, inner * 1.03f);
        const int balls = std::max(int(2.f * kPi * track / (ball * 2.9f)), 6);
        for (int i = 0; i < balls; ++i) {
            const SkPoint at = polar(center_, track, pulse.notch * 1.4f + pulse.roll + float(i) * 2.f * kPi / float(balls));
            metal.setShader(radial({at.x() - ball * .3f, at.y() - ball * .35f}, ball * 1.35f,
                                   {withAlpha(kWhite, alpha), withAlpha(mix(colors_.b, kWhite, .35f), alpha), withAlpha(shade(colors_.b, .18f), alpha)},
                                   {0.f, .35f, 1.f}));
            canvas_.drawCircle(at, ball, metal);
        }
        metal.setShader(nullptr);
        strokeHot(canvas_, circle(center_, hub * 1.06f), colors_.a, (1.6f + 2.f * pulse.punch) * unit_, alpha * .9f, .6f);
        if (!open) {
            // The stone: a table within eight facets, each catching the light by its slope.
            const float edge = inner * .86f, table = edge * .52f, glow = .25f + .75f * std::max(pulse.bass * .8f, pulse.punch);
            constexpr int kFacets = 8;
            for (int facet = 0; facet < kFacets; ++facet) {
                const float a = (float(facet) - .5f) * 2.f * kPi / kFacets, b = a + 2.f * kPi / kFacets, middle = (a + b) * .5f;
                const float facing = .5f + .5f * std::cos(middle + kPi * .72f);
                for (const bool upper : {true, false}) {
                    SkPathBuilder path;
                    if (upper) path.moveTo(polar(center_, table, a)).lineTo(polar(center_, edge, middle)).lineTo(polar(center_, table, b)).close();
                    else path.moveTo(polar(center_, table, b)).lineTo(polar(center_, edge, middle)).lineTo(polar(center_, edge, middle + 2.f * kPi / kFacets)).close();
                    const float lit = (upper ? .22f : .10f) + .75f * facing * facing;
                    metal.setColor4f(withAlpha(mix(shade(colors_.a, lit * (.45f + .55f * glow)), kWhite, .5f * facing * facing * glow), alpha));
                    canvas_.drawPath(path.detach(), metal);
                }
            }
            SkPathBuilder top;
            for (int corner = 0; corner < kFacets; ++corner) {
                const SkPoint at = polar(center_, table, (float(corner) - .5f) * 2.f * kPi / kFacets);
                corner == 0 ? top.moveTo(at) : top.lineTo(at);
            }
            top.close();
            metal.setShader(linear({center_.x() - table, center_.y() - table}, {center_.x() + table, center_.y() + table},
                                   {withAlpha(mix(colors_.a, kWhite, .35f + .5f * glow), alpha), withAlpha(shade(colors_.a, .35f + .45f * glow), alpha)}, {0.f, 1.f}));
            canvas_.drawPath(top.detach(), metal);
            SkPaint fill;
            fill.setAntiAlias(true);
            fill.setBlendMode(SkBlendMode::kPlus);
            fill.setShader(radial(center_, hub * 1.5f, {withAlpha(colors_.a, alpha * .1463f * pulse.punch), withAlpha(colors_.a, alpha * .0585f * pulse.punch),
                                                       withAlpha(colors_.a, 0.f)}, {0.f, .5f, 1.f}));
            canvas_.drawCircle(center_, hub * 1.5f, fill);
        }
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

    SkColor4f jewel_, gold_, steel_, dark_;
};
} // namespace

std::unique_ptr<ClockMovement> brassMovement(SkCanvas& canvas, SkPoint center, float dial, float unit, const PulsePalette& colors) {
    return std::make_unique<BrassMovement>(canvas, center, dial, unit, colors);
}

} // namespace subtitle::skia::viz
