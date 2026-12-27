#pragma once

#include "character_geometry.h"
#include "utopia_transition.h"

namespace subtitle::skia {
struct SignalTransition {
    const CharacterFade& fade;
    const CharacterGeometry& geometry;
    const SingingScale& singingScale;
    const UtopiaTransition& utopia;
    std::optional<float> lineCenter;
    int startMs, endMs;
    // Lyric cells the character exit staggers over; the volume group leaves with the first.
    int cellCount = 1;
    std::optional<float> exitOpacity = std::nullopt;
    std::optional<CharacterTransformState> volumePose;

    CharacterTransformState volumeAt(int time, int index, int count, float x, float y,
                                     const CharacterPivot& groupPivot, std::int64_t doneMs) const {
        if (volumePose) return *volumePose;
        if (exitOpacity) return {.opacity = *exitOpacity};
        // Filling and entry stay per bar; every exit uses the whole group as one character.
        // The group sits before the first lyric cell, so it leaves on that cell's clock
        // (as the geometric exits below do). Ending with the last cell left it lit
        // after the leading text had gone.
        const int fadeSide = fade.side(time, startMs, endMs);
        if (fadeSide > 0)
            return characterTransformAt(fade, time, startMs, endMs, 0, std::max(cellCount, 1), groupPivot);
        if (fadeSide < 0) return at(time, index, count, x, y);
        if (geometry.exitMs > 0 && time >= geometry.exitStart(endMs))
            return geometry.at(time, startMs, endMs, 0, 1, groupPivot, lineCenter);
        if (geometry.inEntryWindow(time, startMs)) return at(time, index, count, x, y);
        if (utopia.inEntryWindow(time, startMs)) return at(time, index, count, x, y);
        if (utopia.leave && time > doneMs) {
            // The signal's flash/fill clock, not the lyric's last character, ends its singing.
            const auto elapsed = int(std::min<std::int64_t>(std::int64_t(time) - doneMs, 750));
            return utopia.exitAt(elapsed, groupPivot, 1.f, UtopiaTransition::ExitMatrix::Signal);
        }
        return {};
    }

    CharacterTransformState at(int time, int index, int count, float x, float y, bool entryOnly = false) const {
        auto group = fade;
        group.delay = count > 1 ? 350 / (count - 1) : 0;
        if (entryOnly) group.exit = false;
        const CharacterPivot pivot{x, x, y};
        // Lamps and bars shear about their own centers.
        if (group.side(time, startMs, endMs) != 0)
            return characterTransformAt(group, time, startMs, endMs, index, count, pivot);
        const bool geometric = entryOnly ? geometry.inEntryWindow(time, startMs) : geometry.inWindow(time, startMs, endMs);
        if (geometric)
            return geometry.at(time, startMs, endMs, index, count, pivot,
                               entryOnly ? std::nullopt : lineCenter, entryOnly);
        if (utopia.inEntryWindow(time, startMs))
            return UtopiaTransition::entryAt(time, startMs, index, count, x, y);
        return {};
    }

    void applyZoomPulse(CharacterTransformState& pose, std::int64_t elapsed, std::int64_t start, std::int64_t end,
                        float x, float y) const {
        const auto pulse = singingScale.at(elapsed, start, end, {x, x, y});
        if (!pulse.transformed) return;
        pose.matrix.preConcat(pulse.matrix);
        pose.transformed = true;
    }
};
}
