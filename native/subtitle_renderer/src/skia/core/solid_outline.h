#pragma once

#include "include/core/SkMaskFilter.h"
#include "include/core/SkPath.h"
#include <cstdint>
#include <optional>

class SkCanvas;
class SkPaint;

namespace subtitle::skia {
struct SolidOutline {
    SkPath path;
    std::uint32_t before, after;
    bool protectBody;
    float width = 0;
    bool poseWithGlyph = false;

    // Keep the widest path for bounds. Only differing phases need a second
    // path. A zero width is a missing layer, never a Skia hairline.
    struct Narrow {
        SkPath path;
        float width;
        bool sung;
    };
    std::optional<Narrow> narrow;
    // Filter only path coverage. The fill, shader and wipe edge stay sharp.
    sk_sp<SkMaskFilter> blur[2] = {};
    float blurPad = 0;
    void setBlur(float unsung, float sung);
    const SkPath& phasePath(bool sung) const {
        return narrow && narrow->sung == sung ? narrow->path : path;
    }
    float phaseWidth(bool sung) const {
        return narrow && narrow->sung == sung ? narrow->width : width;
    }
};

template<class Cell>
bool hasPhaseOutlines(const Cell& cell) {
    return (cell.outline && cell.outline->narrow) || (cell.outerOutline && cell.outerOutline->narrow);
}

template<class Cell>
const SolidOutline* silhouetteOutline(const Cell& cell, bool sung) {
    if (cell.outerOutline && cell.outerOutline->phaseWidth(sung) > 0) return &*cell.outerOutline;
    if (cell.outline && cell.outline->phaseWidth(sung) > 0) return &*cell.outline;
    return nullptr;
}

SkPath prepareOutlinePath(const SkPath& body, float width, bool includeBody = false);
void drawFixedOutline(SkCanvas&, const SkPath&, const SkPaint&, float width);
void drawSupersampledSolidPath(SkCanvas&, const SkPath&, const SkPaint& fill, const SkPaint& composite);
void drawSamplePatternPath(SkCanvas&, const SkPath&, const SkPaint&, bool quantize);
// A posed glyph fill with the Raster target's coverage on a GPU canvas.
// Ganesh draws convex and short concave fills with analytic edge ramps that
// over-cover acute sheared corners and misjudge sub-pixel glyphs; other fills
// already take its software mask, which is the Raster scan converter.
void drawPosedGlyphPath(SkCanvas&, const SkPath&, const SkPaint&);
}
