#pragma once

#include "wipe_front.h"
#include "character_wipe.h"
#include "character_transform.h"
#include "image_fill.h"
#include "solid_outline.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkShader.h"
#include "include/effects/SkImageFilters.h"
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <span>
#include <utility>

namespace subtitle::skia {
struct ShadowState {
    bool enabled = false;
    float x = 0, y = 0;
    std::uint32_t color = 0;
    float blur = 0, spread = 0;
    sk_sp<SkShader> shader;
    ImageFill image;
    bool glyphShader = false;
    MaterialPaint material;

    sk_sp<SkShader> shaderAt(int time, const SkMatrix& matrix) const {
        if (material) return material.shaderAt(time);
        return image ? image.shaderAt(matrix) : shader;
    }

    bool visible() const { return enabled && (x != 0 || y != 0 || blur > 0 || spread > 0)
        && (shader || glyphShader || image || material || (color >> 24)); }
    bool soft() const { return blur > 0.f || spread > 0.f; }
    float extent() const { return visible() ? blur + spread : 0.f; }
};

inline void configureShadowBrush(SkPaint& brush, const ShadowState& state) {
    brush.setAntiAlias(true);
    if (state.spread > 0.f) {
        brush.setStyle(SkPaint::kStrokeAndFill_Style);
        brush.setStrokeWidth(state.spread * 2.f);
        brush.setStrokeJoin(SkPaint::kRound_Join);
        brush.setStrokeCap(SkPaint::kRound_Cap);
    }
}

// A soft shadow's layer covers the silhouette, its spread and the blur kernel.
// The bounds clip the blurred result, so they hold the whole 3-sigma support.
inline SkRect softShadowLayerBounds(const ShadowState& state, const SkRect& silhouette) {
    const float pad = std::ceil(state.spread) + std::ceil(state.blur) + 2.f;
    return silhouette.makeOutset(pad, pad);
}

// Local bounds of a silhouette: the glyph and the outline drawn beneath it.
template <class Cell> SkRect shadowSilhouetteBounds(const Cell& cell) {
    SkRect bounds = cell.path.getBounds();
    if (cell.outerOutline) bounds.join(cell.outerOutline->path.getBounds());
    if (cell.outline) bounds.join(cell.outline->path.getBounds());
    return bounds;
}

// `silhouette` bounds what drawSilhouette paints in the current local coordinates.
template <class DrawSilhouette>
inline void drawShadowState(SkCanvas& canvas, const ShadowState& state, int time, float opacity,
                            const SkRect& silhouette, DrawSilhouette&& drawSilhouette,
                            const SkMatrix* pose = nullptr, bool sharedBlur = false) {
    auto shader = poseGlyphShader(state.shaderAt(time, canvas.getTotalMatrix()), state.glyphShader || state.material, pose);
    // The silhouette overlaps its outline, body and neighbouring cells. Only an
    // opaque hard brush can paint them directly; a translucent one composes the
    // shape first so every covered pixel takes the shadow alpha exactly once.
    const bool opaque = opacity >= 1.f && (shader ? shader->isOpaque() : SkColorGetA(state.color) == 255);
    if ((!state.soft() || sharedBlur) && opaque) {
        SkPaint brush;
        configureShadowBrush(brush, state);
        brush.setColor(shader ? SK_ColorWHITE : state.color);
        brush.setShader(std::move(shader));
        drawSilhouette(brush);
        return;
    }
    if (silhouette.isEmpty()) return;
    const SkRect layerBounds = softShadowLayerBounds(state, silhouette);
    SkPaint layerPaint;
    if (state.blur > 0.f && !sharedBlur)
        layerPaint.setImageFilter(SkImageFilters::Blur(state.blur / 3.f, state.blur / 3.f,
                                                       SkTileMode::kDecal, nullptr));
    if (shader) {
        if (opacity < 1.f) layerPaint.setAlphaf(opacity);
        canvas.saveLayer(&layerBounds, &layerPaint);
        SkPaint maskBrush;
        configureShadowBrush(maskBrush, state);
        maskBrush.setColor(SK_ColorWHITE);
        drawSilhouette(maskBrush);
        SkPaint fillPaint;
        fillPaint.setAntiAlias(true);
        fillPaint.setBlendMode(SkBlendMode::kSrcIn);
        fillPaint.setShader(std::move(shader));
        // On Raster the blur margin is still transparent. Only shade the
        // silhouette and its antialiased spread before filtering the layer.
        if (state.blur > 0 && state.shader && !canvas.recordingContext() && canvas.getTotalMatrix().isTranslate()) {
            const float pad = std::ceil(state.spread) + 2.f;
            canvas.drawRect(silhouette.makeOutset(pad, pad), fillPaint);
        } else {
            canvas.drawPaint(fillPaint);
        }
        canvas.restore();
        return;
    }
    const float alpha = (SkColorGetA(state.color) / 255.f) * opacity;
    if (alpha <= 0.f) return;
    layerPaint.setAlphaf(alpha);
    canvas.saveLayer(&layerBounds, &layerPaint);
    SkPaint solidBrush;
    configureShadowBrush(solidBrush, state);
    solidBrush.setColor(SkColorSetA(state.color, 255));
    drawSilhouette(solidBrush);
    canvas.restore();
}

// 横排阴影采用当前字或音节的时钟，关闭扫色时只在结束点整字切换。
enum class ShadowPhase { Before, Wiping, After };

template <class Cell> ShadowPhase horizontalShadowPhase(const Cell& cell, int time, bool noWipe) {
    if (time >= wipeEnd(cell)) return ShadowPhase::After;
    if (time <= wipeStart(cell)) return ShadowPhase::Before;
    return cell.roleNoWipe.value_or(noWipe) ? ShadowPhase::Before : ShadowPhase::Wiping;
}

inline SkRect horizontalShadowClip(float edge, bool sung, bool reverse) {
    return sung != reverse ? SkRect::MakeLTRB(-1e6f, -1e6f, edge, 1e6f)
                           : SkRect::MakeLTRB(edge, -1e6f, 1e6f, 1e6f);
}

struct StaticShadow {
    ShadowState before, after;
    float outlineWidth = 0, secondaryWidth = 0;

    bool visible() const { return before.visible() || after.visible(); }

    bool sameGeometry() const {
        return before.x == after.x && before.y == after.y
            && before.spread == after.spread && before.blur == after.blur;
    }

    bool uniformPaint() const {
        return sameGeometry() && before.enabled == after.enabled && before.color == after.color
            && !before.glyphShader && !after.glyphShader
            && before.shader == after.shader && !before.material && !after.material
            && before.image.image == after.image.image && before.image.scale == after.image.scale;
    }

    // Blur the joined silhouette once. Two independently blurred halves
    // combined with SrcOver lose alpha along the moving seam. Different
    // offsets, or a one-sided shadow, must keep their own blur footprint.
    template <class Paint>
    void drawPhases(SkCanvas& canvas, const SkRect& bounds, SkVector offset,
                    bool needsBefore, bool needsAfter, bool differentOutlines, Paint&& paint) const {
        if (!differentOutlines && uniformPaint()) {
            if (before.visible()) paint(false, true, false);
            return;
        }
        needsBefore &= before.visible();
        needsAfter &= after.visible();
        const bool sharedBlur = needsBefore && needsAfter && before.blur > 0.f && sameGeometry();
        SkAutoCanvasRestore restore(&canvas, false);
        if (sharedBlur) {
            SkPaint layer;
            const float sigma = before.blur / 3.f;
            layer.setImageFilter(SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, nullptr));
            const auto area = softShadowLayerBounds(before, bounds).makeOffset(offset);
            canvas.saveLayer(&area, &layer);
        }
        if (needsBefore) paint(false, false, sharedBlur);
        if (needsAfter) paint(true, false, sharedBlur);
    }

    template <class Cell> void draw(SkCanvas& canvas, const std::vector<Cell>& cells, int time, const SkRect& ink,
                                   bool vertical = false, bool reverse = false, float opacity = 1.f,
                                   bool noWipe = false, std::span<const StaticShadow> cellShadows = {}) const {
        if ((!visible() && cellShadows.empty()) || ink.isEmpty()) return;
        const bool complete = lineWipeComplete(cells, time);
        const float low = vertical ? ink.top() : ink.left(), high = vertical ? ink.bottom() : ink.right();
        // A reverse vertical before-only shadow keeps its first cell's
        // overhang before the whole-unit clock starts, just as it does during that unit.
        const bool initialReverseShadow = noWipe && vertical && reverse && before.enabled && !after.enabled
            && !cells.empty() && time < wipeStart(cells.front());
        const float edge = initialReverseShadow ? wipeCoordinate(cells.front(), time, reverse, vertical, noWipe)
            : lineWipeFront(cells, time, reverse ? high : low, secondaryWidth / 2 + .5f, reverse, vertical, noWipe);
        drawAt(canvas, cells, ink, time, edge, complete, vertical, reverse, noWipe, opacity, cellShadows);
    }

    template <class Cell>
    void drawAt(SkCanvas& canvas, const std::vector<Cell>& cells, const SkRect& ink,
                int time, float edge, bool complete, bool vertical, bool reverse,
                bool noWipe, float opacity = 1.f,
                std::span<const StaticShadow> cellShadows = {}, bool shareUniformPhases = false) const {
        const bool started = reverse ? edge < ink.bottom() : edge > ink.top();
        const auto paintGroup = [&](const StaticShadow& shadow, std::span<const Cell> group) {
            SkRect phaseBounds[2] = {SkRect::MakeEmpty(), SkRect::MakeEmpty()};
            const bool splitOutline = std::ranges::any_of(group, [](const auto& cell) { return hasPhaseOutlines(cell); });
            const bool splitCells = !vertical && (splitOutline || !shadow.uniformPaint());
            for (const auto& cell : group) {
                const auto bounds = shadowSilhouetteBounds(cell);
                if (!splitCells) {
                    phaseBounds[0].join(bounds);
                    continue;
                }
                const auto phase = horizontalShadowPhase(cell, time, noWipe);
                if (phase != ShadowPhase::After) phaseBounds[0].join(bounds);
                if (phase != ShadowPhase::Before) phaseBounds[1].join(bounds);
            }
            if (vertical) phaseBounds[1] = phaseBounds[0];
            SkRect bounds = phaseBounds[0];
            bounds.join(phaseBounds[1]);
            if (bounds.isEmpty()) return;
            const bool needsBefore = vertical ? !complete : !phaseBounds[0].isEmpty();
            const bool needsAfter = vertical ? started || complete : !phaseBounds[1].isEmpty();
            shadow.drawPhases(canvas, bounds, {shadow.before.x, shadow.before.y}, needsBefore, needsAfter, splitOutline,
                              [&](bool sung, bool uniform, bool sharedBlur) {
                const auto& state = sung ? shadow.after : shadow.before;
                SkAutoCanvasRestore restore(&canvas, true);
                // Vertical shadows split in line coordinates, before translation.
                if (vertical && !uniform && !complete && (started || !shadow.after.enabled)) {
                    const bool low = sung != reverse;
                    clipViewportWipe(canvas, SkRect::MakeLTRB(-1e6f, low ? -1e6f : edge,
                                                              1e6f, low ? edge : 1e6f), 0.f);
                }
                canvas.translate(state.x, state.y);
                const auto drawCell = [&](const Cell& cell, ShadowPhase phase, const SkPaint& brush) {
                    const bool wiping = phase == ShadowPhase::Wiping;
                    SkAutoCanvasRestore side(&canvas, wiping);
                    if (wiping) clipViewportWipe(canvas, horizontalShadowClip(
                        wipeCoordinate(cell, time, reverse), sung, reverse), 0.f);
                    if (const auto* outline = silhouetteOutline(cell, sung))
                        canvas.drawPath(outline->phasePath(sung), brush);
                    canvas.drawPath(cell.path, brush);
                };
                const auto drawCells = [&](const SkPaint* commonBrush) {
                    for (std::size_t index = 0; index < group.size(); ++index) {
                        const auto& cell = group[index];
                        const auto phase = splitCells ? horizontalShadowPhase(cell, time, noWipe)
                                                      : ShadowPhase::Before;
                        if (splitCells && phase == (sung ? ShadowPhase::Before : ShadowPhase::After)) continue;
                        if (commonBrush) {
                            drawCell(cell, phase, *commonBrush);
                        } else {
                            const auto& slot = sung ? cellShadows[index].after : cellShadows[index].before;
                            drawShadowState(canvas, slot, time, opacity, shadowSilhouetteBounds(cell),
                                [&](const SkPaint& brush) { drawCell(cell, phase, brush); }, nullptr, sharedBlur);
                        }
                    }
                };
                // A glyph material in one reading phase must not break the
                // other phase's shared mask into overlapping translucent cells.
                if (shareUniformPhases && !cellShadows.empty() && state.glyphShader) drawCells(nullptr);
                else drawShadowState(canvas, state, time, opacity, phaseBounds[sung],
                                     [&](const SkPaint& brush) { drawCells(&brush); }, nullptr, sharedBlur);
            });
        };
        if (cellShadows.empty() || shareUniformPhases) {
            paintGroup(*this, cells);
        } else {
            for (std::size_t i = 0; i < cells.size(); ++i)
                if (!cells[i].path.isEmpty()) paintGroup(cellShadows[i], {&cells[i], 1});
        }
    }

    struct WipePose {
        CharacterTransformState transform;
        bool before = false;
        std::optional<float> edge;
    };

    template <class Cell, class PoseAt>
    void drawAnimated(SkCanvas& canvas, const std::vector<Cell>& cells, int time, PoseAt&& poseAt,
                      bool vertical = false, bool reverse = false,
                      std::span<const StaticShadow> cellShadows = {}) const {
        for (std::size_t index = 0; index < cells.size(); ++index) {
            const auto& cell = cells[index];
            if (cell.path.isEmpty()) continue;
            const auto& shadow = cellShadows.empty() ? *this : cellShadows[index];
            if (!shadow.visible()) continue;
            const auto pose = poseAt(index);
            if (pose.transform.opacity <= 0.f) continue;
            const auto path = pose.transform.transformed ? cell.path.makeTransform(pose.transform.matrix) : cell.path;
            const float width = shadow.outlineWidth + shadow.secondaryWidth;
            SkRect bounds = path.getBounds();
            if (width > 0) {
                // A posed outline is stroked at full width around the posed glyph.
                if (pose.transform.transformed) bounds.outset(width, width);
                else bounds.join(shadowSilhouetteBounds(cell));
            }
            const auto origin = pose.transform.matrix.mapVector({shadow.before.x, shadow.before.y});
            shadow.drawPhases(canvas, bounds, origin, pose.before || pose.edge.has_value(), !pose.before, hasPhaseOutlines(cell),
                              [&](bool sung, bool uniform, bool sharedBlur) {
                const auto& state = sung ? shadow.after : shadow.before;
                const auto offset = pose.transform.matrix.mapVector({state.x, state.y});
                SkAutoCanvasRestore restore(&canvas, true);
                const bool wiping = !uniform && pose.edge.has_value();
                if (vertical && wiping) {
                    const bool low = sung != reverse;
                    clipViewportWipe(canvas, SkRect::MakeLTRB(-1e6f, low ? -1e6f : *pose.edge,
                                                              1e6f, low ? *pose.edge : 1e6f), 0.f);
                }
                canvas.translate(offset.x(), offset.y());
                drawShadowState(canvas, state, time, pose.transform.opacity, bounds, [&](const SkPaint& paint) {
                    SkAutoCanvasRestore side(&canvas, !vertical && wiping);
                    if (!vertical && wiping) clipViewportWipe(canvas, horizontalShadowClip(*pose.edge, sung, reverse), 0.f);
                    if (const auto* outline = silhouetteOutline(cell, sung)) {
                        if (pose.transform.transformed) {
                            // The fixed stroke replaces the shadow brush's stroke width.
                            // Restore the spread on both sides of the moving outline.
                            drawFixedOutline(canvas, path, paint, outline->phaseWidth(sung) + 2.f * state.spread);
                        } else canvas.drawPath(outline->phasePath(sung), paint);
                    }
                    canvas.drawPath(path, paint);
                }, pose.transform.transformed ? &pose.transform.matrix : nullptr, sharedBlur);
            });
        }
    }
};
}
