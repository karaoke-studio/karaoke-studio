#pragma once

#include "include/core/SkPath.h"
#include <cstdint>

class SkCanvas;
class SkPaint;

namespace subtitle::skia {
struct SolidOutline {
    SkPath path;
    std::uint32_t before, after;
    bool protectBody;
    float width = 0;
    bool poseWithGlyph = false;
};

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
