#include "character_motion.h"
#include "resolved_scene.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkM44.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include "include/effects/SkGradient.h"
#include <algorithm>
#include <cmath>
#include <numbers>

namespace subtitle::skia {
namespace {
constexpr float pi = std::numbers::pi_v<float>;
constexpr SkColor flightWhite = 0xffffe7b8;
// Entry time follows the star's flight. Geometry and release times share the same sweep.
constexpr float sweepStart = .024f, sweepDuration = .635f, turn = sweepStart + sweepDuration;
constexpr float returnStart = .777f, atRest = 1.307f;
constexpr float handoffStart = 1.11f, handoffEnd = 1.53f;
constexpr float leadInEm = .45f, overrunEm = .41f, sweepHeightEm = .31f;
constexpr float arcHeightEm = .27f, arcRippleEm = .105f, returnArcEm = .134f;
constexpr float swingAngle = .098f, lowerSwingAngle = .067f;
constexpr float dropHeightEm = .258f, lowerDropHeightEm = .145f;
constexpr float swingRate = 17.25f, swingDamping = 4.35f;
constexpr float reboundStart = .155f, reboundRate = 26.f, reboundDamping = 11.f;
constexpr float entryTrailEm = 1.24f, lowerTrailEm = .93f;
constexpr float trailStep = .0022f, trailLifetime = .116f, sparkLifetime = .145f;
constexpr int entrySparks = 117;

// Exit time is a fraction of the available exit window.
constexpr float turnEnd = .18f, passEnd = .79f, departureEnd = .982f;
constexpr float returnColorEnd = .28f;
constexpr float startInsetEm = .035f, endInsetEm = .032f, returnHeightEm = .465f;
constexpr float returnTrailEm = 1.44f, returnSparkLifetime = .115f;
constexpr int returnSparks = 120;
constexpr float flashStart = .78f, flashPeak = .884f, flashEnd = .979f;

// Mix only at the handoff. Fixed colors and standalone effects keep their own palette.
std::optional<SkColor> flightTint(std::optional<SkColor> endpoint, float amount) {
    if (!endpoint) return std::nullopt;
    if (amount <= 0.f) return flightWhite;
    if (amount >= 1.f) return endpoint;
    const auto a = SkColor4f::FromColor(flightWhite), b = SkColor4f::FromColor(*endpoint);
    return SkColor4f{std::lerp(a.fR, b.fR, amount), std::lerp(a.fG, b.fG, amount),
                     std::lerp(a.fB, b.fB, amount), std::lerp(a.fA, b.fA, amount)}.toSkColor();
}

SkColor4f trailColor(std::optional<SkColor> color, SkColor4f preset, float white = 0.f) {
    if (!color) return preset;
    const auto c = SkColor4f::FromColor(*color);
    return {std::lerp(c.fR, 1.f, white), std::lerp(c.fG, 1.f, white),
            std::lerp(c.fB, 1.f, white), c.fA * preset.fA};
}

float flightEnd(bool returns) { return returns ? atRest : turn; }

float sweepProgress(float time) {
    return std::clamp((time - sweepStart) / sweepDuration, 0.f, 1.f);
}
}

void CharacterMotion::sparkle(SkCanvas& canvas, SkPoint point, float r, float opacity, std::optional<SkColor> color) {
    if (r < .2f || opacity <= 0.f) return;
    SkAutoCanvasRestore save(&canvas, true);
    canvas.translate(point.x(), point.y());
    SkPaint paint;
    paint.setAntiAlias(true);
    auto tint = SkColor4f::FromColor(0xfffff3b6);
    tint.fA = unit(opacity);
    paint.setColor4f(trailColor(color, tint, .75f));
    SkPathBuilder star;
    star.moveTo(0, -r).quadTo(.08f*r, -.12f*r, .70f*r, 0).quadTo(.08f*r, .12f*r, 0, r)
        .quadTo(-.08f*r, .12f*r, -.70f*r, 0).quadTo(-.08f*r, -.12f*r, 0, -r).close();
    canvas.drawPath(star.detach(), paint);
}

void CharacterMotion::prepareStars(const ResolvedLine& line, int done) {
    for (std::size_t i = 0; i < glyphs_.size(); ++i) {
        auto& glyph = glyphs_[i];
        const auto& cell = line.cells[i];
        const auto center = glyph.ink.isEmpty()
            ? SkPoint{(cell.left + cell.right) * .5f, (cell.top + cell.bottom) * .5f} : glyph.ink.center();
        const float alongCenter = along(vertical_ ? center.y() : center.x());
        if (timing_.starReturn) glyph.cue = passTime(alongCenter);
        if (!timing_.entryMs || glyph.ink.isEmpty()) continue;
        top_ = std::min(top_, glyph.bounds.top());
        // Invert the star's ease once. Wide characters take proportionally
        // longer to cross, but no animation clock is added to the lyric.
        float low = sweepStart, high = turn;
        for (int j = 0; j < 14; ++j) {
            const float middle = (low + high) * .5f;
            if (sweep(middle) < alongCenter) low = middle;
            else high = middle;
        }
        glyph.release = (low + high) * .5f;
    }
    star_ = guide_ ? line.scanline.shape
        : ScanlineShape::make("guiding_star", {255, 161, 39, 255}, .10f * em_, em_, startMs_, endMs_, done);
    if (guide_) {
        entryStarColor_ = line.scanline.guideEndpoint(false);
        returnStarColor_ = line.scanline.guideEndpoint(true);
    }
    // Entry and exit own the star's fade even in a shortened display window.
    star_.displayStart = star_.displayEnd = 0;
    restingY_ = bottom_ + star_.starRadius() + ScanlineShape::starGapEm * em_;
}

std::optional<SkColor> CharacterMotion::dropColor(float time) const {
    return flightTint(entryStarColor_, handoff() ? ease(handoffStart, handoffEnd, time) : 0.f);
}

std::optional<SkColor> CharacterMotion::returnColor(float progress) const {
    return flightTint(returnStarColor_, 1.f - ease(0.f, returnColorEnd, progress));
}

float CharacterMotion::guideEdge(float edge, float progress) const {
    if (!stacked_ || lower_ || !timing_.entryMs) return edge;
    return edge + (vertical_ ? 1.f : -1.f) * .073f * em_ * std::sin(pi * unit(progress));
}

CharacterTransformState CharacterMotion::dropPose(Frame frame, std::size_t index) const {
    const auto& glyph = glyphs_[index];
    const float y = glyph.ink.centerY();
    const float age = frame.entry - glyph.release;
    const float opacity = ease(-.015f, .090f, age);
    if (age >= .85f || opacity <= 0.f) return {.opacity = opacity};
    const float fall = 1.f - ease(-.012f, .156f, age);
    const float t = std::max(age - .104f, 0.f);
    const float swing = std::cos(swingRate * t + .17f * index - .46f) * std::exp(-swingDamping * t)
                      * (1.f - ease(.51f, .74f, t));
    const float theta = -(lower_ ? lowerSwingAngle : swingAngle) * swing;
    const float rebound = age - reboundStart;
    const float spring = rebound > 0.f ? std::sin(reboundRate * rebound) * std::exp(-reboundDamping * rebound)
                                        * (1.f - ease(.30f, .51f, age)) : 0.f;
    const float arm = (y - glyph.bounds.top()) + (lower_ ? .20f : .46f) * em_;
    const float dx = arm * std::sin(theta);
    const float drop = lower_ ? lowerDropHeightEm : dropHeightEm;
    const float dy = em_ * (-drop * fall + .055f * spring) + arm * (std::cos(theta) - 1.f);
    const float scale = 1.f - .13f * fall + .034f * spring;
    const float rotation = -theta * 57.29578f;
    return glyph.transform(opacity, dx, dy, rotation, scale);
}

sk_sp<SkColorFilter> CharacterMotion::entryTint(Frame frame, std::size_t index) const {
    const float amount = .84f * (1.f - ease(.01f, .295f, frame.entry - glyphs_[index].release));
    const auto alpha = unsigned(255.f * amount);
    return alpha ? SkColorFilters::Blend(SkColorSetA(0xffffdf92, alpha), SkBlendMode::kSrcATop) : nullptr;
}

float CharacterMotion::sweep(float time) const {
    const float t = sweepProgress(time);
    const float distance = last_ - first_ + (leadInEm + overrunEm) * em_;
    return first_ - leadInEm * em_ + distance * (.14f * t + .43f * (1.f - std::cos(pi * t)));
}

SkPoint CharacterMotion::flight(float time) const {
    if (time < turn || !handoff()) {
        const float angle = sweepProgress(time) * pi;
        const float height = sweepHeightEm + arcHeightEm * std::sin(angle) + arcRippleEm * std::sin(3.f * angle);
        return {sweep(time), bottom_ - em_ * height};
    }
    if (time < returnStart) {
        const float angle = (time - turn) / (returnStart - turn) * pi;
        return {last_ + (overrunEm + .139f * std::sin(angle)) * em_,
                std::lerp(bottom_ - sweepHeightEm * em_, restingY_, .5f - .5f * std::cos(angle))};
    }
    const float angle = unit((time - returnStart) / (atRest - returnStart)) * pi;
    return {std::lerp(last_ + overrunEm * em_, first_, .5f - .5f * std::cos(angle)),
            restingY_ + returnArcEm * em_ * std::sin(angle) * (.68f + .6f * std::cos(2.f * angle))};
}

void CharacterMotion::drawDropTrail(SkCanvas& canvas, SkPoint head, float time, float scale,
                                    float moving, float opacity) const {
    // Limit the trail by both distance and age, even when the star slows down.
    const float reach = em_ * (lower_ ? lowerTrailEm : entryTrailEm);
    SkPaint paint;
    paint.setAntiAlias(true);
    SkPoint previous = head;
    float travelled = 0.f;
    for (int k = 1; k * trailStep < trailLifetime; ++k) {
        const float age = k * trailStep;
        if (time - age <= .010f) break;
        const auto pos = flight(time - age);
        const float distance = SkPoint::Distance(previous, pos);
        travelled += distance;
        const float u = std::max(travelled / reach, age / trailLifetime);
        if (u >= 1.f) break;
        if (distance >= .01f) {
            const float alpha = opacity * moving * (1.f-u) * (1.f-u);
            const float radius = scale * em_ * (.009f + .044f * (1.f-u));
            const int segments = std::max(1, int(std::ceil(distance / (radius * .55f))));
            const auto color = dropColor(time - age);
            for (int j = 0; j < segments; ++j) {
                const auto center = previous + (pos - previous) * (float(j) / segments);
                paint.setColor4f(trailColor(color, {1.f, .67f, .21f, .14f * alpha}));
                canvas.drawCircle(center, radius, paint);
                paint.setColor4f(trailColor(color, {1.f, .93f, .69f, .43f * alpha}, .55f));
                canvas.drawCircle(center, radius * .45f, paint);
            }
        }
        previous = pos;
    }

    const float phaseEnd = flightEnd(longEntry());
    for (int j = 0; j < entrySparks; ++j) {
        const float spawn = variation(j + 42) * phaseEnd, age = time - spawn;
        if (age < 0.f || age > sparkLifetime) continue;
        auto pos = flight(spawn);
        const float u = std::max(age / sparkLifetime, SkPoint::Distance(pos, head) / (reach * 1.12f));
        if (u >= 1.f) continue;
        const auto color = dropColor(spawn);
        const float m = scale * em_;
        pos.offset(.08f*m*(variation(j+4)-.5f)*u, m*(.23f*(variation(j+13)-.5f)*u + .038f*u*u));
        const float alpha = (1.f-u) * (1.f-u) * moving * opacity;
        const float radius = m * (.005f + .011f * variation(j+2));
        if (j % 5 == 0) sparkle(canvas, pos, 2.45f * radius, alpha, color);
        else {
            paint.setColor4f(trailColor(color, {1.f, .87f, .59f, alpha}, .55f));
            canvas.drawCircle(pos, radius, paint);
        }
    }
}

void CharacterMotion::drawStar(SkCanvas& canvas, Frame frame) const {
    const float time = frame.entry;
    const float fade = handoff() ? 1.f : 1.f - ease(.63f, .78f, time);
    const float opacity = ease(0.f, .064f, time) * fade;
    if (opacity <= 0.f) return;
    SkAutoCanvasRestore save(&canvas, true);
    if (vertical_) canvas.rotate(90.f);
    if (reverse_) canvas.scale(-1.f, 1.f);
    const auto head = flight(time);
    // The initial sweep keeps its sparkle pattern and pulse when the guide is toggled.
    const float phaseEnd = flightEnd(longEntry());
    const float arrival = flightEnd(handoff());
    const float moving = 1.f - ease(arrival - .083f, arrival + .125f, time);
    const float crossing = 1.f - ease(.655f, .804f, time);
    const float scale = lower_ ? 1.f - .27f * crossing : 1.f;
    if (moving > 0.f) drawDropTrail(canvas, head, time, scale, moving, opacity);

    canvas.translate(head.x(), head.y());
    canvas.scale(scale, scale);
    canvas.translate(-head.x(), -head.y());
    const auto color = dropColor(time);
    const float bright = 1.f - ease(.59f, 1.28f, time);
    if (bright > 0.f) {
        glow(canvas, head, em_*.465f, opacity*.64f*bright*(lower_ ? .60f : 1.f), color.value_or(goldGlow));
        sparkle(canvas, head, em_*.285f*bright, opacity*bright*(lower_ ? .64f : 1.f), color);
    }
    // Freeze the resting star at the singing clock's first sample.
    const int phase = singMs_ + int(std::min(0.f, time - phaseEnd) * 930.f);
    star_.withStarColor(color).drawStar(canvas, phase, head, opacity * (lower_ ? 1.f - .22f * crossing : 1.f),
                                        false, false);
}

void CharacterMotion::drawDropThread(SkCanvas& canvas, Frame frame, std::size_t index,
                                     const CharacterTransformState& pose) const {
    const auto& cell = glyphs_[index];
    const float age = frame.entry - cell.release;
    const float opacity = ease(0.f, .092f, age) * (1.f - ease(.51f, .785f, age)) * (lower_ ? .61f : 1.f);
    if (opacity <= 0.f) return;

    // Each short thread vanishes independently. Keep the start within
    // the current cell on vertical columns and clear of preceding rows.
    const auto tip = pose.matrix.mapPoint({cell.ink.centerX(), cell.bounds.top() - .066f*em_});
    const float rise = (lower_ ? .205f : .66f + .18f * variation(int(index) + 13)) * em_;
    const SkPoint anchor{cell.ink.centerX(), vertical_ ? cell.bounds.top() - .18f * em_ : top_ - rise};
    if (tip.y() <= anchor.y() + .036f * em_) return;
    const SkPoint start = anchor + (tip - anchor) * ease(.51f, .80f, age);
    const SkPoint axis[] = {start, tip};
    const SkColor4f colors[] = {{1.f,.66f,.22f,0.f}, {1.f,.79f,.30f,.61f}, {1.f,.96f,.75f,.97f}};
    const float stops[] = {0.f, .44f, 1.f};
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setStrokeCap(SkPaint::kRound_Cap);
    paint.setShader(SkShaders::LinearGradient(axis, SkGradient({colors, stops, SkTileMode::kClamp},
                                                               SkGradient::Interpolation{})));
    paint.setAlphaf(opacity);
    paint.setStrokeWidth(em_ * .0118f);
    canvas.drawLine(start, tip, paint);
    paint.setShader(nullptr);
    paint.setColor(0xffffc052);
    paint.setAlphaf(opacity);
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeWidth(.011f * em_);
    canvas.drawCircle(tip, .026f * em_, paint);
    const float pulse = unit(1.f-std::abs(age-.175f)*5.f) + unit(1.f-std::abs(age-.682f)*10.f);
    glow(canvas, tip, .16f * em_, pulse * .66f * opacity);
    paint.setStyle(SkPaint::kFill_Style);
    paint.setColor(0xffffe8a0);
    paint.setAlphaf(opacity);
    canvas.drawCircle(tip, .013f * em_, paint);
    sparkle(canvas, start + (tip-start) * (.17f + .80f*ease(.105f,.58f,age)), em_*.039f, opacity);
}

float CharacterMotion::returnEase(float u) { return .63f * u + .37f * ease(0.f, 1.f, u); }

float CharacterMotion::returnBandOpacity(float progress) {
    return 1.f - ease(turnEnd, passEnd, progress);
}

// All motion is in writing-axis coordinates: +x follows the song, +y points
// away from the text. The return curves up from the guide into the letters.
float CharacterMotion::passTime(float center) const {
    const float distance = std::max(1.f, last_ - first_ - (startInsetEm + endInsetEm) * em_);
    const float fraction = unit((last_ - startInsetEm * em_ - center) / distance);
    float low = 0.f, high = 1.f;
    for (int i = 0; i < 16; ++i) {
        const float mid = (low + high) * .5f;
        if (returnEase(mid) < fraction) low = mid;
        else high = mid;
    }
    return std::lerp(turnEnd, passEnd, (low + high) * .5f);
}

SkPoint CharacterMotion::returnPath(float t) const {
    const float begin = last_ - startInsetEm * em_, end = first_ + endInsetEm * em_;
    const float y = textEdge_ - returnHeightEm * em_;
    if (t < turnEnd) {
        // Hermite turn: continue forward briefly, then face the start of the line.
        const float q = unit(t / turnEnd);
        const float out = q * (1.f - q) * (1.f - q), back = q * q * (1.f - q);
        const float blend = ease(0.f, 1.f, q);
        const float dx = .052f * (1.f - blend) + .54f * out + 1.24f * back;
        return {begin + dx * em_, std::lerp(restingY_, y, blend) - .30f * em_ * out};
    }
    if (t < passEnd) {
        const float u = (t - turnEnd) / (passEnd - turnEnd);
        const float arc = .24f * std::sin(pi * u) + .071f * std::sin(3.f * pi * u);
        return {std::lerp(begin, end, returnEase(u)), y - em_ * arc};
    }
    const float u = unit((t - passEnd) / (departureEnd - passEnd));
    return {end - .60f * em_ * (1.f - std::pow(1.f - u, 2.8f)),
            y + em_ * (.15f * std::sin(pi * u) - .86f * ease(.08f, 1.f, u))};
}

SkPoint CharacterMotion::pagePoint(SkPoint point) const {
    const float along = reverse_ ? -point.x() : point.x();
    return vertical_ ? SkPoint{-point.y(), along} : SkPoint{along, point.y()};
}

CharacterTransformState CharacterMotion::returnPose(Frame frame, std::size_t index) const {
    const auto& glyph = glyphs_[index];
    const float x = glyph.ink.centerX(), y = glyph.ink.centerY();
    const float age = frame.exit - glyph.cue;
    const float pull = ease(-.080f, .050f, age);
    const float windup = ease(-.120f, -.074f, age) * (1.f - pull);
    const auto point = pagePoint(returnPath(frame.exit));
    const float arc = std::sin(pi * pull);
    const auto drift = pagePoint({.046f * em_ * arc, em_ * (.035f * windup - .138f * arc)});
    // Lift first and accelerate toward the star along the writing axis.
    const float dx = (point.x() - x) * (vertical_ ? pull : pull * pull) + drift.x();
    const float dy = (point.y() - y) * (vertical_ ? pull * pull : pull) + drift.y();
    const float rotation = (reverse_ ? -1.f : 1.f) * (-10.f * arc + (variation(int(index) + 37) - .5f) * 5.f * windup);
    const float scale = 1.f + .047f * windup - .92f * pull;
    const float opacity = 1.f - ease(.42f, .93f, pull);
    return glyph.transform(opacity, dx, dy, rotation, scale);
}

const char CharacterMotion::returnLight[] = R"(
    float3 gold = mix(float3(1.0, 0.62, 0.20), float3(1.0, 0.865, 0.46),
                      smoothstep(0.1, 0.98, float(src.a)));
    lit = gold * smoothstep(0.035, 0.46, level);
)";

SkV3 CharacterMotion::returnTintClock(Frame frame) {
    return {frame.exit + .125f, .120f, 1.f};
}

void CharacterMotion::drawReturnGlow(SkCanvas& canvas, Frame frame, const Glyph& cell,
                                     const CharacterTransformState& pose) const {
    const float age = frame.exit - cell.cue;
    const float light = ease(-.105f, -.01f, age) * (1.f - ease(.01f, .125f, age));
    glow(canvas, pose.matrix.mapPoint(cell.ink.center()), .80f * em_, .52f * light);
}

void CharacterMotion::drawReturnTrail(SkCanvas& canvas, SkPoint head, float t) const {
    // A short, tapered trail on the actual curve. Sample by arc length to
    // avoid dark gaps on long lines and limit work even on very wide layouts.
    SkPaint paint;
    paint.setAntiAlias(true);
    SkPoint previous = head;
    const float reach = returnTrailEm * em_;
    float length = 0.f, next = 0.f;
    constexpr int samples = 75;
    for (int i = 1; i <= samples && next < reach; ++i) {
        const float lag = returnTrailSpan * i / samples;
        if (lag > t) break;
        const auto point = returnPath(t - lag);
        const auto delta = point - previous;
        const float distance = delta.length();
        const auto color = returnColor(t - lag);
        while (next < length + distance && next < reach) {
            const auto pos = previous + delta * ((next - length) / distance);
            const float u = std::max(lag / returnTrailSpan, next / reach);
            const float weight = (1.f-u) * (1.f-u) * (1.f - ease(.96f, 1.f, t));
            const float r = em_ * (.005f + .031f * (1.f-u));
            paint.setColor4f(trailColor(color, {1.f, .52f, .045f, .092f * weight}));
            canvas.drawCircle(pos, r * 2.25f, paint);
            paint.setColor4f(trailColor(color, {1.f, .72f, .23f, .34f * weight}, .35f));
            canvas.drawCircle(pos, r, paint);
            paint.setColor4f(trailColor(color, {1.f, .97f, .75f, .75f * weight}, .75f));
            canvas.drawCircle(pos, r * .38f, paint);
            next += std::max(.35f, .56f * r);
        }
        length += distance;
        previous = point;
    }
}

void CharacterMotion::drawReturnSparks(SkCanvas& canvas, float t) const {
    SkPaint paint;
    paint.setAntiAlias(true);
    for (int i = 0; i < returnSparks; ++i) {
        const float spawn = .11f + .82f * variation(i*3 + 121);
        const float age = (t - spawn) / returnSparkLifetime;
        if (age <= 0.f || age >= 1.f) continue;
        const float fade = std::sin(age*pi) * (1.f - ease(.932f, 1.f, t));
        auto point = returnPath(spawn);
        const auto color = returnColor(spawn);
        const float side = variation(i*4 + 73) - .48f;
        point.offset(em_ * (.10f * age + .09f * variation(3*i + 7)), em_ * side * (.14f + .54f * age));
        const float r = em_ * (.006f + .012f * variation(2*i + 21));
        if (i % 5 == 1) sparkle(canvas, point, r * 2.7f * fade, .92f * fade, color);
        else {
            paint.setColor4f(trailColor(color, {1.f, .82f, .42f, .83f * fade}, .55f));
            canvas.drawCircle(point, r, paint);
        }
    }

    // Each glyph flashes at the instant the star reaches its center.
    for (std::size_t i = 0; i < glyphs_.size(); ++i) {
        const auto& glyph = glyphs_[i];
        if (glyph.ink.isEmpty()) continue;
        const float dt = t - glyph.cue;
        const float light = ease(-.045f, .025f, dt) * (1.f - ease(.024f, .144f, dt));
        if (light <= 0.f) continue;
        auto point = returnPath(glyph.cue);
        const auto color = returnColor(glyph.cue);
        point.offset(.30f * em_ * dt, -em_ * (.105f + .98f * dt));
        glow(canvas, point, .38f * em_, .50f * light, color.value_or(goldGlow));
        sparkle(canvas, point, em_ * light * (.074f + .026f * variation(53 + int(i))), light, color);
    }
}

void CharacterMotion::drawReturn(SkCanvas& canvas, float t) const {
    SkAutoCanvasRestore local(&canvas, true);
    if (vertical_) canvas.rotate(90.f);
    if (reverse_) canvas.scale(-1.f, 1.f);
    const auto head = returnPath(t);
    const float alpha = (guide_ ? 1.f : ease(0.f, .07f, t)) * (1.f - ease(.908f, .986f, t));
    const float charge = ease(0.f, .12f, t);
    const float flash = ease(flashStart, flashPeak, t) * (1.f - ease(flashPeak, flashEnd, t));
    const float strength = charge * (.88f + .12f * std::sin(26.f * t));

    drawReturnTrail(canvas, head, t);
    drawReturnSparks(canvas, t);
    if (alpha <= 0.f) return;
    const auto color = returnColor(t);
    glow(canvas, head, (.51f + .34f * flash) * em_, (.53f * strength + .4f * flash) * alpha, color.value_or(goldGlow));
    const float scale = (1.f + .35f * charge + .48f * flash) * alpha;
    canvas.translate(head.x(), head.y());
    canvas.scale(scale, scale);
    star_.withStarColor(color).drawStar(canvas, exitStart() + int(timing_.exitMs * t), {0, 0}, alpha, false, false);
    sparkle(canvas, {0, 0}, em_ * (.185f * strength + .087f * flash), alpha * .73f, color);
}
} // namespace subtitle::skia
