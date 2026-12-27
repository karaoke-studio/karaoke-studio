#include "character_motion.h"
#include "resolved_scene.h"
#include "wipe_front.h"

#include "include/core/SkCanvas.h"
#include "include/core/SkM44.h"
#include "include/core/SkPaint.h"
#include "include/effects/SkGradient.h"
#include "include/effects/SkImageFilters.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
float CharacterMotion::unit(float x) { return std::clamp(x, 0.f, 1.f); }

float CharacterMotion::ease(float start, float end, float x) {
    const float u = unit((x - start) / (end - start));
    return u * u * (3.f - 2.f * u);
}

float CharacterMotion::variation(int index) {
    const float v = std::sin(index * 171.343f + 29.13f) * 4615.494f;
    return v - std::floor(v);
}

void CharacterMotion::glow(SkCanvas& canvas, SkPoint point, float radius, float opacity, SkColor color) {
    if (opacity <= 0.f) return;
    auto rgb = SkColor4f::FromColor(color);
    const SkColor4f colors[] = {{1.f, .97f, .78f, .92f}, {rgb.fR, rgb.fG, rgb.fB, .60f},
                                {rgb.fR, rgb.fG, rgb.fB, .19f}, {rgb.fR, rgb.fG, rgb.fB, 0.f}};
    const float stops[] = {0.f, .22f, .51f, 1.f};
    SkPaint brush;
    brush.setShader(SkShaders::RadialGradient(point, radius,
        SkGradient({colors, stops, SkTileMode::kClamp}, SkGradient::Interpolation{})));
    brush.setAlphaf(unit(opacity));
    canvas.drawCircle(point, radius, brush);
}

CharacterMotion::CharacterMotion(const ResolvedLine& line, float starEdge)
    : em_(std::max(line.characterMotion.fontPx, 1.f)), startMs_(line.startMs), endMs_(line.endMs),
      guide_(line.scanline.shape.guidingStar()), stacked_(line.characterMotion.stacked), lower_(line.characterMotion.lowerLane),
      vertical_(line.vertical), reverse_(line.wipeRightToLeft) {
    if (line.cells.empty()) return;
    singMs_ = wipeStart(line.cells.front());
    int done = wipeEnd(line.cells.back());
    SkRect ink = SkRect::MakeEmpty();
    glyphs_.reserve(line.cells.size());
    for (const auto& cell : line.cells) {
        // Respect the timing plan, including pauses, repeated checkpoints and
        // authored cells whose display window leaves no time for a transition.
        singMs_ = std::min(singMs_, wipeStart(cell));
        done = std::max(done, wipeEnd(cell));
        auto box = cell.bitmap ? cell.bitmap->box : cell.path.computeTightBounds();
        ink.join(box);
        auto& glyph = glyphs_.emplace_back();
        glyph.ink = glyph.bounds = box;
    }
    if (ink.isEmpty()) return;
    const auto& motion = line.characterMotion;
    timing_ = {motion.entryMs, motion.exitMs, motion.exit == "star_return"};
    timing_.clip(singMs_ - startMs_, endMs_ - done);

    const auto& head = line.cells.front();
    const auto& tail = line.cells.back();
    first_ = along(vertical_ ? (reverse_ ? head.bottom : head.top) : (reverse_ ? head.right : head.left));
    last_ = along(vertical_ ? (reverse_ ? tail.top : tail.bottom) : (reverse_ ? tail.left : tail.right));
    last_ = std::max(last_, first_ + 1.f);
    bottom_ = vertical_ ? -starEdge : starEdge;
    textEdge_ = vertical_ ? -ink.left() : ink.bottom();
    top_ = ink.top();
    for (const auto& group : line.rubyGroups) {
        if (!group.fadeOwner) continue;
        auto& owner = glyphs_.at(*group.fadeOwner);
        for (const auto& cell : group.cells) owner.bounds.join(cell.path.getBounds());
    }
    if (timing_.entryMs || timing_.starReturn) prepareStars(line, done);
    if (timing_.exitMs && motion.exit == "candle_out") prepareCandles(line);
    if (timing_.exitMs) {
        // Map positions on the writing axis to exit cues once. A short
        // blend at each cell boundary keeps shared outlines and halos seamless.
        std::vector<SkColor4f> times;
        std::vector<float> stops;
        times.reserve(2 * glyphs_.size());
        stops.reserve(2 * glyphs_.size());
        const auto add = [&](float pos, float delay) {
            times.push_back({0.f, 0.f, 0.f, delay});
            stops.push_back(pos);
        };
        add(0.f, glyphs_.front().cue);
        float previous = 0.f;
        for (std::size_t i = 0; i < glyphs_.size(); ++i) {
            const auto& cell = line.cells[i];
            const float center = along(vertical_ ? (cell.top + cell.bottom) * .5f : (cell.left + cell.right) * .5f);
            const float pos = std::clamp((center - first_) / (last_ - first_), previous, 1.f);
            if (i > 0 && pos > previous) {
                add(std::lerp(previous, pos, .32f), glyphs_[i - 1].cue);
                add(std::lerp(previous, pos, .68f), glyphs_[i].cue);
            }
            previous = pos;
        }
        add(1.f, glyphs_.back().cue);
        const auto point = [&](float p) { return vertical_ ? SkPoint{0, along(p)} : SkPoint{along(p), 0}; };
        const SkPoint axis[] = {point(first_), point(last_)};
        exitCues_ = SkShaders::LinearGradient(axis,
            SkGradient({times, stops, SkTileMode::kClamp}, SkGradient::Interpolation{}));
    }
}

void CharacterMotion::Timing::clip(int lead, int tail) {
    entryMs = std::clamp(lead, 0, entryMs);
    exitMs = std::clamp(tail, 0, exitMs);
    starReturn = starReturn && exitMs > 0;
}

CharacterMotion::Frame CharacterMotion::Timing::at(int elapsed, int remaining, bool handoff) const {
    if (elapsed < 0 || remaining <= 0) return {};
    if (entryMs && (elapsed < entryMs || handoff)) {
        const float t = float(elapsed) / entryMs;
        return {std::min(t, 1.f) * (longEntry() ? 1.8f : 1.62f), -1.f};
    }
    if (exitMs && remaining <= exitMs) {
        const float progress = float(exitMs - remaining) / exitMs;
        return {-1.f, starReturn ? progress : 2.25f * progress};
    }
    return {};
}

CharacterMotion::Frame CharacterMotion::at(int timeMs) const {
    return timing_.at(timeMs - startMs_, endMs_ - timeMs, timeMs < singMs_ && handoff());
}

float CharacterMotion::Timing::bandOpacity(int elapsed, int remaining) const {
    const auto frame = at(elapsed, remaining);
    if (frame.entering()) return ease(0.f, .65f, frame.entry);
    if (frame.leaving()) return starReturn ? returnBandOpacity(frame.exit) : 1.f - ease(.35f, 1.55f, frame.exit);
    return 1.f;
}

float CharacterMotion::bandOpacity(int timeMs) const {
    return timing_.bandOpacity(timeMs - startMs_, endMs_ - timeMs);
}

CharacterTransformState CharacterMotion::Glyph::transform(float opacity, float dx, float dy, float rotation,
                                                          float scale) const {
    const float x = ink.centerX(), y = ink.centerY();
    CharacterTransformState state;
    state.opacity = opacity;
    if (state.opacity > 0.f && (scale != 1.f || rotation != 0.f || dx != 0.f || dy != 0.f)) {
        state.matrix.setTranslate(x + dx, y + dy);
        state.matrix.preRotate(rotation);
        state.matrix.preScale(scale, scale);
        state.matrix.preTranslate(-x, -y);
        state.transformed = true;
    }
    return state;
}

CharacterTransformState CharacterMotion::pose(Frame frame, std::size_t index) const {
    if (frame.entering()) return dropPose(frame, index);
    return timing_.starReturn ? returnPose(frame, index) : candlePose(frame, glyphs_[index]);
}

sk_sp<SkImageFilter> CharacterMotion::exitTint(Frame frame) const {
    // Keep the fill, outlines, readings, glow and leading signal together as
    // the star or the flame reaches them. Preserve white highlights and coverage.
    // Keep one shader for both exits so Metal evaluates the same color arithmetic.
    static const auto effect = [] {
        SkString code(R"(
        uniform shader ink;
        uniform shader cues;
        uniform float3 clock;
        half4 main(float2 p) {
            half4 src = ink.eval(p);
            if (src.a <= 0.0) return src;
            float amount = smoothstep(0.0, clock.y, clock.x - float(cues.eval(p).a));
            float3 c = saturate(float3(src.rgb) / max(float(src.a), 0.0001));
            float peak = max(c.r, max(c.g, c.b));
            float level = 0.28 * peak + 0.72 * dot(c, float3(0.26, 0.61, 0.13));
            float3 lit;
            if (clock.z > 0.0) {
        )");
        code.append(returnLight);
        code.append(R"(
            } else {
        )");
        code.append(candleLight);
        code.append(R"(
            }
            // Protect neutral highlights while tinting saturated colors.
            float white = min(c.r, min(c.g, c.b));
            float tint = amount * (1.0 - smoothstep(0.55, 1.0, white));
            return half4(mix(float3(src.rgb), lit * src.a, tint), src.a);
        }
        )");
        auto fx = SkRuntimeEffect::MakeForShader(code);
        if (!fx.effect) throw std::runtime_error(fx.errorText.c_str());
        return fx.effect;
    }();
    SkRuntimeShaderBuilder filter(effect);
    filter.child("cues") = exitCues_;
    filter.uniform("clock") = timing_.starReturn ? returnTintClock(frame) : candleTintClock(frame);
    return SkImageFilters::RuntimeShader(filter, 0.f, "ink", nullptr);
}

void CharacterMotion::drawBehind(SkCanvas& canvas, Frame frame, std::size_t index,
                                 const CharacterTransformState& pose) const {
    const auto& cell = glyphs_[index];
    if (cell.ink.isEmpty()) return;
    if (frame.entering()) drawDropThread(canvas, frame, index, pose);
    else if (timing_.starReturn) drawReturnGlow(canvas, frame, cell, pose);
    else drawCandleGlow(canvas, frame, cell);
}

void CharacterMotion::drawExit(SkCanvas& canvas, Frame frame) const {
    if (timing_.starReturn) drawReturn(canvas, frame.exit);
    else drawCandles(canvas, frame);
}
} // namespace subtitle::skia
