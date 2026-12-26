#pragma once

#include "character_wipe.h"
#include "scanline_feather.h"
#include "scanline_image.h"
#include "scanline_paint.h"
#include "scanline_shape.h"
#include "wipe_front.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkRect.h"
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <memory>
#include <optional>
#include <vector>

namespace subtitle::skia {
// The horizontal highlight band follows the existing GPU's
// single line-level wipe front;
// only cells whose closed wipe window contains the sample repaint inside it,
// so timing gaps and pauses carry no band. Clocks are the cells' own resolved
// clocks; nothing is retimed here.
struct ScanlineBand {
    bool enabled = false;
    float halfWidth = .5f;          // max(width, 1) / 2 in physical pixels
    ScanlinePaint paint;
    float solidPad = 4;             // primary + secondary outline width + 4
    float restingPad = .5f;         // secondary outline width / 2 + 0.5
    float softness = 0;            // Physical pixels, limited to the band half-width.
    bool rightToLeft = false;
    bool rubyHighlight = false;
    bool vertical = false;
    ScanlineShape shape;
    std::shared_ptr<const ScanlineImage> image;
    ScanlineGradients gradients;
    bool energyPulse = false;

    // Cells in singing order share one color per run. Fixed palettes need no table.
    std::vector<SkColor> guideColors;
    std::optional<SkColor> guideColor(std::size_t index) const {
        if (guideColors.empty()) return std::nullopt;
        return guideColors[index];
    }
    std::optional<SkColor> guideEndpoint(bool end) const {
        if (guideColors.empty()) return std::nullopt;
        return end ? guideColors.back() : guideColors.front();
    }

    bool repaintsGlyphs() const { return !image || image->showBand; }

    // Band clips are snapped to whole pixels: Ganesh resolves a fractional
    // non-AA rect differently for a draw that also has an anti-aliased path
    // clip (a protected outline) than for the body, which then lets a column
    // of outline through the body at the clip edge.
    static SkRect pixelAligned(const SkRect& r) { return SkRect::Make(r.round()); }

    // A procedural shape fades the ordinary band with its display-window fade.
    float alphaAt(int t) const { return shape ? shape.fadeAt(t) : 1.f; }

    template <class Cell> static bool sweeping(const Cell& c, int t) {
        const int start = wipeStart(c), end = wipeEnd(c);
        return start != end && start <= t && t <= end;
    }
    // The GPU's wipeEdge, or nothing once the line is complete or nothing is sung.
    template <class Cell>
    std::optional<float> frontAt(const std::vector<Cell>& cells, int t, float inkStart, bool requirePaint = true) const {
        if (!enabled || (requirePaint && !paint.visible()) || cells.empty() || lineWipeComplete(cells, t))
            return std::nullopt;
        const float edge = lineWipeFront(cells, t, inkStart, restingPad, rightToLeft, vertical);
        if (rightToLeft ? edge >= inkStart : edge <= inkStart) return std::nullopt;
        return edge;
    }
    // The annotation and singing passes repaint each phase with physical-width
    // feather slices. The glyph stack is composed opaquely first and the slice
    // weights are applied once, so a translucent body never lets its outline
    // layer show through; the blend mode applies to the composed stack.
    // paintSlice(target, layer, after, opacity) receives opacity 1 and draws normally;
    // ``alpha`` (fades) also applies to the composed stack.
    template <class PaintSlice>
    void drawSlices(SkCanvas& canvas, float front, PaintSlice&& paintSlice, float alpha = 1.f) const {
        if (alpha <= 0.f) return;
        const int count = std::clamp(int(std::lround(halfWidth * 2.f)), 1, 64);
        for (const bool after : {false, true}) {
            const bool negativeSide = after != rightToLeft;
            const float lo = negativeSide ? front - halfWidth : front;
            const float hi = negativeSide ? front : front + halfWidth;
            SkAutoCanvasRestore keep(&canvas, true);
            const SkRect side = vertical ? SkRect::MakeLTRB(-1e6f, lo - 1.f, 1e6f, hi + 1.f)
                                         : SkRect::MakeLTRB(lo - 1.f, -1e6f, hi + 1.f, 1e6f);
            canvas.clipRect(pixelAligned(side), SkClipOp::kIntersect, false);
            if (canvas.isClipEmpty()) continue;
            drawScanlineLayer(canvas, nullptr, paint.blend, alpha, [&](SkCanvas& target) {
                for (int layer = 0; layer < 3; ++layer) paintSlice(target, layer, after, 1.f);
                maskScanlineSide(target, front, halfWidth, softness, count, negativeSide, vertical);
            });
        }
    }
    // Utopia singing: the line front only gates the band. Each sweeping cell
    // repaints its posed layers around its own front. Horizontal glyphs
    // use their transformed edge, while vertical glyphs use a fixed cell.
    // alphaOf(index) is the cell's uniform opacity, applied to its composed stack.
    template <class Cell, class EdgeOf, class AlphaOf, class PaintLayer>
    void drawPosed(SkCanvas& canvas, const std::vector<Cell>& cells, int t, float inkStart,
                   EdgeOf&& edgeOf, AlphaOf&& alphaOf, PaintLayer&& paintLayer) const {
        if (!repaintsGlyphs() || !frontAt(cells, t, inkStart)) return;
        for (std::size_t i = 0; i < cells.size(); ++i) {
            const auto& c = cells[i];
            if (!sweeping(c, t)) continue;
            const float edge = edgeOf(i);
            const float start = vertical ? c.top : c.left;
            const float end = vertical ? c.bottom : c.right;
            if (!(edge - halfWidth < end + solidPad && start - solidPad < edge + halfWidth)) continue;
            drawSlices(canvas, edge, [&](SkCanvas& target, int layer, bool after, float opacity) {
                paintLayer(target, i, layer, after, opacity);
            }, alphaOf(i));
        }
    }
    // paintCell(target, index, sung) repaints one cell's stack with the palette side.
    template <class Cell, class PaintCell>
    void draw(SkCanvas& canvas, const std::vector<Cell>& cells, int t, float inkStart, float inkTop, PaintCell&& paintCell) const {
        const auto front = frontAt(cells, t, inkStart);
        if (!front || !repaintsGlyphs()) return;
        const float bandStart = *front - halfWidth, bandEnd = *front + halfWidth;
        const SkRect band = vertical ? SkRect::MakeLTRB(-1e6f, bandStart, 1e6f, bandEnd)
                                    : SkRect::MakeLTRB(bandStart, -1e6f, bandEnd, 1e6f);
        // The cells are composed opaquely in one layer and the band coverage
        // (feather or hard edge) is applied once, so an anti-aliased edge never
        // lets an outline layer show through the body painted over it.
        SkRect layer = vertical ? band.makeOutset(0.f, 1.f) : band.makeOutset(1.f, 0.f);
        if (!layer.intersect(canvas.getLocalClipBounds())) return;
        // Whole pixels, so the coverage mask reaches every pixel the layer holds.
        layer = SkRect::Make(layer.roundOut());
        const SkRect covered = pixelAligned(vertical ? band.makeOutset(0.f, 1.f) : band.makeOutset(1.f, 0.f));
        const auto paintCells = [&](SkCanvas& target, bool sung) {
            for (std::size_t i = 0; i < cells.size(); ++i) {
                const auto& c = cells[i];
                const float cellStart = vertical ? c.top : c.left;
                const float cellEnd = vertical ? c.bottom : c.right;
                if (!sweeping(c, t) || !(bandStart < cellEnd + solidPad && cellStart - solidPad < bandEnd)) continue;
                SkAutoCanvasRestore keep(&target, true);
                target.clipRect(covered, SkClipOp::kIntersect, false);
                paintCell(target, i, sung);
            }
        };
        drawScanlineLayer(canvas, &layer, paint.blend, 1.f, [&](SkCanvas& target) {
            if (paint.splitAtFront()) {
                // Both phases meet where the text itself changes color, so no
                // unlit stripe is left at the front. A scaled line keeps the
                // fractional front, and adding the two coverages fills its pixels.
                const auto matrix = target.getTotalMatrix();
                const float edge = matrix.isTranslate() ? localWipeEdge(matrix, *front, vertical) : *front;
                SkPaint sum;
                sum.setBlendMode(SkBlendMode::kPlus);
                for (const bool sung : {false, true}) {
                    const bool positiveSide = sung == rightToLeft;
                    target.saveLayer(layer, &sum);
                    paintCells(target, sung);
                    maskScanlineSlice(target, positiveSide ? edge : -1e6f, positiveSide ? 1e6f : edge, vertical);
                    target.restore();
                }
            } else {
                paintCells(target, false);
            }
            if (softness > 0) {
                const float maskLeft = (vertical ? layer.fLeft : band.fLeft) - solidPad;
                const float maskTop = (vertical ? band.fTop : inkTop) - solidPad;
                applyScanlineFeather(target, layer, *front, halfWidth, softness, maskLeft, maskTop, vertical);
            } else {
                maskScanlineSlice(target, bandStart, bandEnd, vertical);
            }
        });
    }
};
}
