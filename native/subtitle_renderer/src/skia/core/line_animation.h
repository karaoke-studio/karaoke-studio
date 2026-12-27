#pragma once

#include <algorithm>

namespace subtitle::skia {
struct LineAnimation {
    struct State { float opacity, dx, dy; float squash = 0.f; };

    int inMs = 0;
    int outMs = 0;
    float inDx = 0, inDy = 0, outDx = 0, outDy = 0;
    bool quantizeOpacity = false;
    // Stable distances from canonical font/lane geometry. Draw-state updates
    // select a direction without reconstructing that geometry.
    float slideDistance = 0, riseDistance = 0;

    int puddingInMs = 0, puddingOutMs = 0;
    float puddingEm = 0.f;
    bool hasPudding() const { return puddingInMs > 0 || puddingOutMs > 0; }
    bool active() const { return inMs > 0 || outMs > 0 || hasPudding(); }

    // 与 QPainter/悬停样片共用同一组分段相位。短显示窗口降低振幅，保住首字。
    State puddingAt(int visibleMs, int duration, bool entering) const {
        const auto p = std::clamp(float(visibleMs) / float(duration), 0.f, 1.f);
        if (p >= .94f) return {1.f, 0.f, 0.f};
        const auto ramp = [p](float a, float b) {
            const auto t = std::clamp((p - a) / (b - a), 0.f, 1.f);
            return t * t * (3.f - 2.f * t);
        };
        const float amplitude = std::min(1.f, duration / 160.f);
        const float squash = entering
            ? ramp(.24f,.44f) - 1.30f*ramp(.44f,.69f) + .30f*ramp(.69f,.94f)
            : -.30f*ramp(.08f,.30f) + 1.30f*ramp(.30f,.60f) - ramp(.60f,.94f);
        return {ramp(0.f,.27f), 0.f, -.30f * puddingEm * amplitude * (1.f - ramp(0.f,.38f)),
                amplitude * squash};
    }

    State entryAt(int time, int start) const {
        float entry = 1.f;
        if (inMs > 0) {
            const float remaining = 1.f - std::clamp(float(time - start) / float(inMs), 0.f, 1.f);
            entry = 1.f - remaining * remaining;
        }
        if (puddingInMs > 0 && time < start + puddingInMs)
            return puddingAt(time - start, puddingInMs, true);
        return {entry, (1.f - entry) * inDx, (1.f - entry) * inDy};
    }

    State at(int time, int start, int end, bool includeEntry = true, bool includeExit = true) const {
        const auto entry = includeEntry ? entryAt(time, start) : State{1.f, 0.f, 0.f};
        if (!includeExit) return entry;
        float exit = 1.f;
        if (outMs > 0) {
            const float remaining = std::clamp(float(end - time) / float(outMs), 0.f, 1.f);
            exit = remaining * remaining;
        }
        if (puddingOutMs > 0 && time > end - puddingOutMs) {
            const auto out = puddingAt(end - time, puddingOutMs, false);
            return {entry.opacity * out.opacity, entry.dx, entry.dy + out.dy, entry.squash + out.squash};
        }
        return {entry.opacity * exit, entry.dx + (1.f - exit) * outDx,
                entry.dy + (1.f - exit) * outDy, entry.squash};
    }
};
}
