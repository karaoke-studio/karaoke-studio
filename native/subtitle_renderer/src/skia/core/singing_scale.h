#pragma once

#include "character_transform.h"

namespace subtitle::skia {
struct SingingScale {
    bool active = false;
    bool zoomPulse = false;
    int curveLevel = 1;
    int peakPercent = 125;
    float puddingStrength = 0.f;
    int puddingSpeedPct = 100;

    SkMatrix peakMatrix(const CharacterPivot& pivot) const {
        // Width and height peak at different instants. Reserve their union for glow.
        if (puddingStrength > 0.f) {
            const float delta = .06f * puddingStrength;
            return puddingMatrix(pivot, puddingWidth(pivot, delta), 1.f + delta);
        }
        return active ? matrix(pivot, zoomPulse ? float(peakPercent) / 100.f : 1.15f) : SkMatrix::I();
    }

    CharacterTransformState at(std::int64_t time, std::int64_t start, std::int64_t end, const CharacterPivot& pivot) const {
        if (!active || end <= start || time <= start) return {};
        if (puddingStrength > 0.f) {
            // Scale only the pose clock. The note still determines amplitude
            // and settling, and a slow rebound may outlast its own wipe.
            const auto elapsed = (time - start) * puddingSpeedPct;
            const auto duration = std::min<std::int64_t>(end - start, 200);
            if (elapsed >= duration * 100) return {};
            // One smoothstep per moving cell. Fast syllables get just the first
            // rebound, with progressively less stretch as the window narrows.
            const float p = float(elapsed) / float(duration * 100);
            const float amplitude = puddingStrength * std::min(1.f, float(duration) / 150.f);
            const auto ease = [](float t) { return t * t * (3.f - 2.f * t); };
            const float settle = std::clamp((float(duration) - 120.f) / 60.f, 0.f, 1.f);
            float squash;
            if (p < .20f) squash = ease(p * 5.f);
            else if (p < .50f) squash = 1.f - 1.5f * ease((p - .20f) / .30f);
            else if (p < .75f) squash = -.50f + (.50f + .16f * settle) * ease((p - .50f) * 4.f);
            else squash = .16f * settle * (1.f - ease((p - .75f) * 4.f));
            if (squash == 0.f) return {};
            const float delta = .06f * amplitude * squash;
            return {1.f, puddingMatrix(pivot, puddingWidth(pivot, delta), 1.f - 2.f * delta), true};
        }
        float scale = 1.f;
        if (zoomPulse && time < end + 300) {
            const double fraction = time < end ? 1.0 - double(time - start) / (end - start)
                                               : double(time - end) / 300;
            double powered = fraction;
            for (int exponent = 1; exponent < curveLevel; ++exponent) powered *= fraction;
            scale = float(1.0 + (peakPercent / 100.0 - 1.0) * (1.0 - powered));
        } else if (!zoomPulse && time < end) {
            const int ramp = std::min(int(float(end - start) * .25f), 100);
            if (ramp == 0) return {};
            const auto peak = start + ramp;
            const float progress = time <= peak ? float(time - start) / ramp : float(end - time) / (end - peak);
            scale = 1.f + .15f * progress;
        }
        if (scale == 1.f) return {};
        CharacterTransformState state;
        state.matrix = matrix(pivot, scale);
        state.transformed = true;
        return state;
    }

private:
    float puddingWidth(const CharacterPivot& pivot, float delta) const {
        if (delta <= 0.f || puddingStrength <= 1.5f) return 1.f + delta;
        // Above 150% blend from the old peak to a width that fits this cell.
        // Scale the entire squash curve so the sides never hit a hard stop.
        const float halfWidth = std::max(1.f, (pivot.layoutRight - pivot.layoutLeft) * .5f);
        const float margin = std::min(pivot.inkLeft - pivot.layoutLeft, pivot.layoutRight - pivot.inkRight);
        const float room = std::clamp((margin - pivot.wipePad) / halfWidth, 0.f, .12f);
        const float peak = .09f + (room - .09f) * ((puddingStrength - 1.5f) / 2.5f);
        return 1.f + delta * (peak / (.06f * puddingStrength));
    }

    static SkMatrix puddingMatrix(const CharacterPivot& pivot, float sx, float sy) {
        SkMatrix pose;
        pose.setScale(sx, sy, (pivot.layoutLeft + pivot.layoutRight) * .5f, pivot.baseline);
        return pose;
    }

    SkMatrix matrix(const CharacterPivot& pivot, float scale) const {
        const float x = zoomPulse ? (pivot.layoutLeft + pivot.layoutRight) * .5f : pivot.layoutLeft;
        const float y = zoomPulse ? pivot.centerY : pivot.baseline;
        return SkMatrix::MakeAll(scale, 0, x * (1.f - scale), 0, scale, y * (1.f - scale), 0, 0, 1);
    }
};
}
