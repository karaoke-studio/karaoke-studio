#pragma once

#include "character_geometry.h"
#include "character_motion.h"
#include "line_animation.h"
#include "utopia_transition.h"
#include "role_effect.h"
#include <algorithm>
#include <cmath>
#include <numbers>
#include <optional>

namespace subtitle::skia {
enum class CharacterStage { Entry, Singing, Exit };

// The original fade and Utopia curves use fixed windows. Change only
// the sample time so a role can shorten them without retiming the song.
inline int rolePhaseTime(int elapsed, int duration, int window) {
    if (window == duration) return std::clamp(elapsed, 0, duration);
    return int(std::int64_t(std::clamp(elapsed, 0, duration)) * window / duration);
}

inline CharacterTransformState lineMotionPose(LineAnimation::State sample, const SkRect& bounds, float em) {
    CharacterTransformState pose;
    pose.opacity = sample.opacity;
    pose.matrix.setTranslate(sample.dx, sample.dy);
    if (sample.squash != 0.f && !bounds.isEmpty()) {
        const auto& b = bounds;
        const float limit = .45f * em;
        pose.matrix.preTranslate(b.centerX(), b.bottom());
        pose.matrix.preScale(1.f + sample.squash * std::min(.075f, limit / std::max(b.width(), 1.f)),
                             1.f - sample.squash * std::min(.18f, limit / std::max(b.height(), 1.f)));
        pose.matrix.preTranslate(-b.centerX(), -b.bottom());
    }
    pose.transformed = !pose.matrix.isIdentity();
    return pose;
}

inline CharacterTransformState inheritedLinePose(const LineAnimation& line, const CellMotion& motion,
        bool entering, int elapsed, int duration) {
    const auto& effect = motion.effect;
    LineAnimation transition;
    transition.puddingEm = line.puddingEm;
    if (effect == "pudding_bounce") {
        (entering ? transition.puddingInMs : transition.puddingOutMs) = duration;
    } else {
        (entering ? transition.inMs : transition.outMs) = duration;
        if (effect == "slide_in") transition.inDx = line.slideDistance;
        if (effect == "slide_out") transition.outDx = line.slideDistance;
        if (effect == "rise") (entering ? transition.inDy : transition.outDy) = entering ? line.riseDistance : -line.riseDistance;
    }
    return lineMotionPose(transition.at(elapsed, 0, duration), motion.bounds, line.puddingEm);
}

inline CharacterTransformState roleTransition(const RoleEffect& fx, const CellMotion& motion,
        bool entering, int elapsed, int duration, int index, const CharacterPivot& pivot,
        const LineAnimation& line, const UtopiaTransition& utopia, const SingingScale& singing, float zoom) {
    const auto& effect = motion.effect;
    if (effect == "fade" || effect == "slide_in" || effect == "slide_out" || effect == "rise"
        || effect == "pudding_bounce")
        return inheritedLinePose(line, motion, entering, elapsed, duration);
    if (effect == "char_fade" || effect == "char_drip" || effect == "spin_flip") {
        const auto kind = effect == "char_drip" ? CharacterFade::Kind::Drip
            : effect == "spin_flip" ? CharacterFade::Kind::Spin : CharacterFade::Kind::Fade;
        const int delay = fx.runCount > 1 ? 350 / (fx.runCount - 1) : 0;
        const CharacterFade fade{entering, !entering, 0, delay, kind, kind};
        return characterTransformAt(fade, rolePhaseTime(elapsed, duration, 600), 0, 600,
                                    index, fx.runCount, pivot);
    }
    if (effect == "utopia") {
        if (entering) {
            return UtopiaTransition::entryAt(rolePhaseTime(elapsed, duration, 700), 0, index, fx.runCount,
                        singing.zoomPulse ? .5f * (pivot.layoutLeft + pivot.layoutRight) : pivot.layoutLeft,
                        singing.zoomPulse ? pivot.centerY : pivot.baseline);
        }
        return utopia.exitAt(rolePhaseTime(elapsed, duration, 750), pivot, zoom, singing.zoomPulse
            ? UtopiaTransition::ExitMatrix::ZoomGlyph : UtopiaTransition::ExitMatrix::Glyph);
    }
    const auto window = std::clamp(duration, 120, 3000);
    const CharacterGeometry geometry{entering ? effect : "", entering ? "" : effect,
                                    entering ? window : 0, entering ? 0 : window, 0, fx.em};
    return geometry.at(rolePhaseTime(elapsed, duration, window), 0, window, index, fx.runCount,
                       pivot, fx.runBounds.centerX(), false, zoom);
}

inline bool elasticRoleTransition(const CellMotion& phase) {
    return phase.effect == "drop" || phase.effect == "float" || phase.effect == "pop";
}

// The selected span supplies one clock and one pivot. Wipe positions and
// particle cues still use each cell's own timestamps.
template<class Line>
inline std::optional<CharacterTransformState> roleMotionAt(const Line& line, const RoleEffect& fx,
        int local, CharacterStage inherited, int time, const CharacterPivot& pivot,
        int start, int end, int followingDone, const SingingScale** pudding = nullptr) {
    const bool entry = fx.entry.effect != "inherit";
    const bool exit = fx.exit.effect != "inherit";
    const bool sing = fx.sing.effect != "inherit";
    if ((!entry && !exit && !sing) || (inherited == CharacterStage::Entry && !entry)
        || (inherited == CharacterStage::Exit && !exit))
        return std::nullopt;

    const int displayStart = line.startMs, displayEnd = line.endMs;
    const auto& singing = sing ? fx.singingScale : line.singingScale;
    if (fx.characterMotion) {
        const auto frame = fx.characterMotion->at(time);
        if (frame.active()) return fx.characterMotion->pose(frame, local);
    }
    const bool elasticIn = elasticRoleTransition(fx.entry);
    const bool elasticOut = elasticRoleTransition(fx.exit);
    const auto inBoundary = elasticIn || fx.entry.scope == "line" ? fx.entry.startMs : fx.runStartMs;
    // Utopia releases a cell as soon as the following letter is sung. A shared
    // reading releases all its base cells together on the same prepared clock.
    const bool utopiaExit = fx.exit.effect == "utopia" && fx.exit.durationMs > 0;
    const auto outBoundary = elasticOut || fx.exit.scope == "line" ? fx.exit.endMs : fx.runEndMs;
    const int inMs = std::min(fx.entry.durationMs, inBoundary - displayStart);
    const int outStart = utopiaExit ? followingDone
                                    : std::max(outBoundary, displayEnd - fx.exit.durationMs);
    const int outMs = std::min(fx.exit.durationMs, displayEnd - outStart);
    const bool entering = entry && fx.entry.effect != "none" && fx.entry.strength > 0.f
        && fx.entry.effect != "star_drop" && inMs > 0 && time < displayStart + inMs;
    const bool leaving = exit && fx.exit.effect != "none" && fx.exit.strength > 0.f
        && fx.exit.effect != "candle_out" && fx.exit.effect != "star_return"
        && outMs > 0 && time >= outStart;
    if (entering && !elasticIn)
        return roleTransition(fx, fx.entry, true, time - displayStart, inMs, local, pivot,
                              line.animation, line.utopiaTransition, singing, 1.f);
    if (leaving && !elasticOut) {
        const float zoom = singing.zoomPulse ? singing.at(time, start, end, pivot).matrix.getScaleX() : 1.f;
        return roleTransition(fx, fx.exit, false, time - outStart, outMs, local, pivot,
                              line.animation, line.utopiaTransition, singing, zoom);
    }
    if (!entering && !leaving) {
        if (!sing && inherited == CharacterStage::Singing) return std::nullopt;
        // An explicit "off" cancels just the inherited transition. A simultaneous
        // singing beat still belongs to the active cell.
        if (!sing || fx.sing.effect == "none" || fx.sing.effect == "no_wipe" || singing.active
            || fx.sing.effect == "pudding_sing") {
            if (pudding && singing.puddingStrength > 0.f) *pudding = &singing;
            return singing.at(time, start, end, pivot);
        }
    }
    const auto& role = entering ? fx.entry : leaving ? fx.exit : fx.sing;
    CharacterTransformState pose;
    if (role.strength <= 0.f || role.bounds.isEmpty()) return pose;

    constexpr float pi = std::numbers::pi_v<float>;
    const auto ease = [](float t) {
        t = std::clamp(t, 0.f, 1.f);
        return t * t * (3.f - 2.f * t);
    };
    const float em = std::max(fx.em, 1.f);
    const float extent = std::max(role.bounds.width(), role.bounds.height());
    // Bound the travel of the outermost letters when a whole line tilts.
    const float reach = std::min(1.f, 1.8f * em / extent);
    const float direction = (role.first & 1) ? 1.f : -1.f;
    float dx = 0.f, dy = 0.f, tilt = 0.f, sx = 1.f, sy = 1.f;
    if (entering || leaving) {
        const float phase = entering ? float(time - displayStart) / inMs
                                     : 1.f - float(displayEnd - time) / outMs;
        // Stagger whole spans in singing order. A single span gets the full window.
        const int count = role.count;
        const float stagger = role.last - role.first + 1 < count ? (entering ? .50f : .43f) : 0.f;
        const float delay = stagger * role.first / std::max(count - 1, 1);
        const float p = std::clamp((phase - delay) / (1.f - stagger), 0.f, 1.f);
        const float q = 1.f - p;
        if (entering) {
            if (p >= 1.f) return pose;
            pose.opacity = ease(p / .22f);
            sx = sy = 1.f + q * q * (1.48f - 2.48f * q);
            tilt = direction * 19.f * q * q;
            if (role.effect == "drop") {
                dy = -.69f * q * q * q + .14f * q * std::sin(2.6f * pi * p);
            } else if (role.effect == "float") {
                dx = .28f * q * std::sin(6.f * p + 4.f * role.first);
                dy = .8f * q * q;
            } else {
                dy = .60f * q * q * q;
            }
        } else {
            if (p <= 0.f) return pose;
            pose.opacity = ease(q / .30f);
            sx = sy = 1.f - p * p;
            if (role.effect == "drop") {
                dy = .70f * p * p;
                sy = (1.f + .6f * std::sin(pi * p)) * ease(q / .40f);
                tilt = direction * 12.f * p * p;
            } else if (role.effect == "float") {
                dx = .32f * std::sin(3.f * role.first) * p * p;
                dy = -.87f * p * p;
                tilt = direction * 23.f * p;
            } else {
                sx = sy = ease(q);
                dy = -.36f * std::sin(pi * p);
                tilt = direction * 34.f * p;
            }
        }
        // Strength changes the overshoot, never the fully hidden/resting endpoints.
        const auto spring = [&](float s) {
            return 1.f + (s - 1.f) * (s > 1.f ? role.strength : std::min(1.f, role.strength));
        };
        sx = spring(sx);
        sy = spring(sy);
    } else {
        if (!sing || role.effect == "none" || role.endMs <= role.startMs) return pose;
        const bool group = role.first != role.last;
        const auto pulse = [time](int start, int duration) {
            const int elapsed = time - start;
            if (elapsed <= 0 || elapsed >= duration) return 0.f;
            const float value = std::sin(pi * elapsed / duration);
            return value * value;
        };
        // A shared pickup peaks just before the first glyph's own bounce.
        // Keep each pivot in place, including during the group accent.
        const float accent = role.runAccent * pulse(fx.runStartMs - 45, 275);
        const float beat = pulse(role.startMs, group ? 275 : 330);
        if (accent == 0.f && beat == 0.f) return pose;
        const float hit = beat * role.strength;
        const float scale = 1.f + .09f * accent;
        sx = scale * (1.f + .08f * hit * reach);
        sy = scale * (1.f + .13f * hit * std::min(1.f, 1.8f * em / role.bounds.height()));
        dy = -.12f * accent - (role.effect == "bounce" ? .13f : role.effect == "lift" ? .17f : .20f) * beat;
        if (role.effect == "swing") tilt = direction * 8.f * beat;
    }
    if (pose.opacity <= 0.f) return pose;
    const float cx = role.bounds.centerX(), cy = role.bounds.centerY();
    pose.matrix.setTranslate(cx + em * role.strength * dx, cy + em * role.strength * dy);
    pose.matrix.preRotate(tilt * reach * role.strength);
    pose.matrix.preScale(sx, sy);
    pose.matrix.preTranslate(-cx, -cy);
    pose.transformed = true;
    return pose;
}
}
