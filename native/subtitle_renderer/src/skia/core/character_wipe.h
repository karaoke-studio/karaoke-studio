#pragma once

#include "../../effects/wipe_clock.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkShader.h"
#include <cmath>

namespace subtitle::skia {
// A moving scissor changes how Skia rasterizes curves, even away from the
// cut. Mask the covered pixels instead, leaving the vector bounds unchanged.
void clipWipePixels(SkCanvas& canvas, const SkRect& pixels);

// In an untranslated or translated line the cut can be evaluated directly
// in the paint. Both child shaders see their original coordinates.
inline float localWipeEdge(const SkMatrix& matrix, float edge, bool vertical) {
    const float origin = vertical ? matrix.getTranslateY() : matrix.getTranslateX();
    return float(std::ceil(double(edge + origin) - .5)) - origin;
}

struct WipePaint {
    bool sung;
    sk_sp<SkShader> shader;
};

WipePaint hardWipePaint(const SkRect& bounds, float edge, bool vertical, bool reverse,
                        sk_sp<SkShader> before, SkColor beforeColor,
                        sk_sp<SkShader> after, SkColor afterColor);

inline void clipViewportWipe(SkCanvas& canvas, SkRect clip, float viewportHeight, bool bitmap = false) {
    // Partition the split at device pixels. Antialiased half-planes blend
    // the boundary pixel twice and can lose opacity even with identical paint.
    const SkMatrix transform = canvas.getTotalMatrix();
    if (viewportHeight == 0.f) {
        if (!transform.rectStaysRect()) {
            canvas.clipRect(clip);
            return;
        }
        const auto device = transform.mapRect(clip);
        // Match the reference's aliased clip: a pixel center on the boundary
        // belongs to the side starting there. Ganesh and Raster round a
        // fractional rect differently at such ties.
        const auto edge = [](float value) { return float(std::ceil(double(value) - .5)); };
        const auto pixels = SkRect::MakeLTRB(edge(device.left()), edge(device.top()),
                                             edge(device.right()), edge(device.bottom()));
        if (!transform.isIdentity()) canvas.resetMatrix();
        if (bitmap) canvas.clipRect(pixels);
        else clipWipePixels(canvas, pixels);
        if (!transform.isIdentity()) canvas.setMatrix(transform);
        return;
    }
    // Direct2D clips each wipe side to the device-aligned bounds of its
    // transformed rectangle. Glow sources keep their own unrotated clips.
    clip.fTop = -2.f * viewportHeight;
    clip.fBottom = 2.f * viewportHeight;
    canvas.resetMatrix();
    const auto device = transform.mapRect(clip);
    if (bitmap) canvas.clipRect(device);
    else clipWipePixels(canvas, SkRect::Make(device.round()));
    canvas.setMatrix(transform);
}

// The transformed glyph uses the original authored curve, without the
// static-ink overlap endpoint applied to ordinary horizontal coverage.
inline float transformedWipeRatio(std::span<const krok::subtitle::native::WipePoint> points,
                                  bool adjusted, int start, int end, int time) {
    if (time <= start) return 0.f;
    if (points.size() < 2)
        return float(double(time) - start) / float(std::max(double(end) - start, 1.0));
    const auto& previous = points[points.size() - 2];
    if (time < previous.timeMs || (!adjusted && time <= end))
        return krok::subtitle::native::effects::wipePositionAt(points, time);
    if (end == previous.timeMs) return 1.f;
    return previous.position + (1.f - previous.position)
        * float(double(time) - previous.timeMs) / float(double(end) - previous.timeMs);
}

inline float transformedWipeEdge(float originX, float left, float right, float ratio, float pad, bool rtl = false) {
    // The existing GPU rounds the transformed ink in line-local coordinates.
    const float lo = std::floor(left - originX) - pad;
    const float hi = std::ceil(right - originX) + pad;
    const float swept = std::max(hi - lo, 1.f) * ratio;
    return rtl ? originX + (hi - swept) : originX + lo + swept;
}
}
