#pragma once
#include "include/core/SkMatrix.h"
#include "include/core/SkPath.h"
#include <algorithm>
#include <cstdint>
#include <memory>
#include <vector>

namespace subtitle::skia {
// 每种字体和描边只准备一份候选字库。原文的字距、基线、画笔和唱字时钟始终不变。
struct ScrambleGlyph {
    SkPath body, stroke, outer;
    SkRect ink;
    SkPath thin, thinOuter;
};
using ScrambleAlphabet = std::vector<ScrambleGlyph>;

struct TextScramble {
    struct Slot {
        std::size_t index; // 走字顺序，跳过空格、空计时单元和导唱符
        std::shared_ptr<const ScrambleAlphabet> alphabet;
        float centerX, anchorY, width, height; // 横排 anchorY 为基线，竖排为单元中点
    };
    std::vector<Slot> letters;
    std::uint32_t seed = 0;

    // 用离显示窗端点的毫秒数驱动换码，回拖和不同帧率下同一时刻的结果相同。
    template<class Cell>
    std::size_t apply(float phase, int elapsedMs, const std::vector<Cell>& original,
                      std::vector<Cell>& frame) const {
        // 给最后一个字留半拍的定格，退场镜像播放。
        const auto fixed = std::size_t((1.f - phase) * (float(letters.size()) + .5f));
        if (fixed >= letters.size()) return original.size();
        const auto tick = std::uint32_t(elapsedMs / 80);
        frame = original;
        for (auto i = fixed; i < letters.size(); ++i) {
            const auto& slot = letters[i];
            auto& cell = frame[slot.index];
            auto n = seed + std::uint32_t(slot.index) * 0x9e3779b9u + tick * 0x85ebca6bu;
            n ^= n >> 16;
            n *= 0x7feb352du;
            n ^= n >> 15;
            const auto& glyph = (*slot.alphabet)[n % slot.alphabet->size()];
            const auto& ink = glyph.ink;
            const bool vertical = slot.height > 0.f;
            const float sx = std::min(1.f, slot.width / ink.width());
            const float sy = vertical ? std::min(1.f, slot.height / ink.height()) : 1.f;
            const auto place = SkMatrix::Translate(slot.centerX, slot.anchorY)
                .preScale(sx, sy).preTranslate(-ink.centerX(), vertical ? -ink.centerY() : 0.f);
            cell.path = glyph.body.makeTransform(place);
            if (cell.outline) cell.outline->path = glyph.stroke.makeTransform(place);
            if (cell.outerOutline) cell.outerOutline->path = glyph.outer.makeTransform(place);
            if (cell.outline && cell.outline->narrow)
                cell.outline->narrow->path = glyph.thin.makeTransform(place);
            if (cell.outerOutline && cell.outerOutline->narrow)
                cell.outerOutline->narrow->path = glyph.thinOuter.makeTransform(place);
        }
        return letters[fixed].index;
    }
};
}
