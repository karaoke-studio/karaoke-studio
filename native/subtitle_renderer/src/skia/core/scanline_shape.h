#pragma once

#include "../../model/paint_types.h"
#include "include/core/SkPaint.h"
#include "include/core/SkImageFilter.h"
#include "include/core/SkRect.h"
#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <vector>

class SkCanvas;
namespace subtitle::skia {
// 将当前走字锋面内的笔画沿垂直于扫色的方向鼓起。正文、描边与高亮共用一次采样。
sk_sp<SkImageFilter> energyPulseFilter(float front, float halfWidth, const SkRect& ink, bool vertical);

// scanline_shape_schema=1: the existing GPU's procedural flame column and
// rising bubbles at the line's scanline front, in the solid `color` mode.
// The flame raster comes from the shared effects math; geometry, colours and
// the display-window fade mirror the GPU exactly. Drawn after text and ruby.
struct ScanlineShape {
    enum class Kind : std::uint8_t { None, Flame, Bubble, Image, GuidingStar };
    Kind kind = Kind::None;
    float bandWidth = 1;   // Physical scanline width.
    float fontPx = 1;      // Physical font size of the line style.
    krok::subtitle::native::RgbaColor outer, inner, core;
    int displayStart = 0, displayEnd = 0, lastCharEnd = 0;

    explicit operator bool() const { return kind != Kind::None; }
    static ScanlineShape make(const std::string& shape, krok::subtitle::native::RgbaColor base, float bandWidth,
                              float fontPx, int displayStart, int displayEnd, int lastCharEnd);
    // Shape opacity; it also scales the ordinary band while a shape is active.
    float fadeAt(int timeMs) const;
    // Gap from the outer reading to both the moving and resting star.
    static constexpr float starGapEm = .044f;
    float starRadius() const;
    bool guidingStar() const { return kind == Kind::GuidingStar; }
    struct GuideColor {
        SkColor solid = SK_ColorTRANSPARENT;
        float start = 0.f, scale = 0.f;
        std::vector<SkColor> samples;
        void prepare(const SkRect& ink, bool vertical, SkPaint fill, std::optional<SkPaint> before);
        SkColor at(float edge) const;
        SkColor boundary(bool high) const {
            if (samples.empty()) return solid;
            return high ? samples.back() : samples.front();
        }
    };
    struct StarSample {
        SkPoint center;
        float opacity;
        std::optional<SkColor> color;
    };
    ScanlineShape withStarColor(std::optional<SkColor>) const;
    SkPoint starCenter(float front, float crossEdge, float progress, bool vertical) const;
    void drawGuide(SkCanvas&, int timeMs, bool vertical, bool reverse,
                   const std::function<std::optional<StarSample>(int)>& sample,
                   std::optional<float> trailProgress = {}) const;
    void drawStar(SkCanvas&, int timeMs, SkPoint center, float opacity, bool vertical, bool reverse) const;
    void draw(SkCanvas&, int timeMs, float front, const SkRect& bodyInk, std::optional<float> rubyTop) const;
};
}
