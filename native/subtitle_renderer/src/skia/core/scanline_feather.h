#pragma once
#include "scanline_paint.h"
#include "include/core/SkBlender.h"
#include "include/core/SkRect.h"
#include "include/core/SkRefCnt.h"

class SkCanvas;

namespace subtitle::skia {
void applyScanlineFeather(SkCanvas&, const SkRect& layer, float front, float halfWidth,
                         float softness, float maskLeft, float maskTop, bool vertical = false);
void clipScanlineSlice(SkCanvas&, float low, float high, bool vertical = false);
// DstIn masks applied once to an opaquely composed glyph stack, so a
// translucent edge never lets an outline layer show through the body.
// Pixel coverage of [low, high] along the band axis:
void maskScanlineSlice(SkCanvas&, float low, float high, bool vertical = false);
// One phase side of a feathered band: the sum of the physical-width slices
// (smoothstep weight per slice) on the sung or unsung side of the front.
void maskScanlineSide(SkCanvas&, float front, float halfWidth, float softness, int count,
                      bool negativeSide, bool vertical = false);
// Destination-alpha-preserving blenders for Screen / Add scanline highlights
// (null for Normal). Safe for transparent exports without silhouette bloat.
sk_sp<SkBlender> scanlineBlender(ScanlineBlendMode mode);
// Smoothstep crossfade mask (DstIn) for soft karaoke wipe transitions.
void applyWipeFeatherMask(SkCanvas&, const SkRect& bounds, float edge, float halfFeather,
                          bool after, bool vertical, bool rtl);
}
