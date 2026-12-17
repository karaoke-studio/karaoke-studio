#pragma once
#include "include/core/SkRect.h"
#include <string_view>

class SkCanvas;
class SkImage;

namespace subtitle::skia {
enum class VisualExitKind { None, Wind, Burn, Digital, Crystal, Crt, Glitch, Vhs, Hologram };
enum class VisualSweepDirection { Writing, Left, Right, Up, Down };

struct VisualExit {
    VisualExitKind kind = VisualExitKind::None;
    int durationMs = 0;
    int singingBoundaryMs = 0;
    float fontPx = 40.f;
    VisualSweepDirection direction = VisualSweepDirection::Writing;
    bool entering = false;

    static VisualExitKind fromId(std::string_view id);
    float entryProgress(int timeMs, int displayStartMs) const;
    float exitProgress(int timeMs, int displayEndMs) const;
    bool fadesLineBand() const {
        return kind == VisualExitKind::Crt || kind == VisualExitKind::Glitch
            || kind == VisualExitKind::Vhs || kind == VisualExitKind::Hologram;
    }
    // source 与字形外框均使用截图局部坐标，碎屑始终取自当前笔画和注音的真实颜色。
    void composite(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                   float progress, bool vertical, bool reverse, float gridBudgetArea) const;

private:
    void drawSignal(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em) const;
};
} // namespace subtitle::skia
