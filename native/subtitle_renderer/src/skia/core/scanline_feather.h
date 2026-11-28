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
// Destination-alpha-preserving blenders for Screen / Add scanline highlights
// (null for Normal). Safe for transparent exports without silhouette bloat.
sk_sp<SkBlender> scanlineBlender(ScanlineBlendMode mode);
// Smoothstep crossfade mask (DstIn) for soft karaoke wipe transitions.
void applyWipeFeatherMask(SkCanvas&, const SkRect& bounds, float edge, float halfFeather,
                          bool after, bool vertical, bool rtl);
}
