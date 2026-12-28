#include "stroke_flash.h"
#include "wipe_group.h"
#include "character_wipe.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace subtitle::skia {
namespace {
template <class Color>
void paintRubyLayer(SkCanvas& canvas, SkPaint& brush, const ResolvedCell& cell, int layer, bool sung, Color&& color,
                    float opacity = 1.f, sk_sp<SkShader> shader = {}) {
    const auto paint = [&](const SkPath& path, std::uint32_t before, std::uint32_t after) {
        brush.setShader(shader);
        brush.setColor(shader ? SK_ColorWHITE : color(before, after));
        if (opacity < 1.f) brush.setAlphaf(brush.getAlphaf() * opacity);
        canvas.drawPath(path, brush);
    };
    if (layer == 2) {
        paint(cell.path, cell.before, cell.after);
        return;
    }
    const auto& stroke = layer == 0 ? cell.outerOutline : cell.outline;
    if (!stroke || stroke->phaseWidth(sung) <= 0) return;
    SkAutoCanvasRestore restore(&canvas, stroke->protectBody);
    if (stroke->protectBody) {
        canvas.clipPath(cell.path, SkClipOp::kDifference, true);
        if (layer == 0 && cell.outline) canvas.clipPath(cell.outline->phasePath(sung), SkClipOp::kDifference, true);
    }
    if (stroke->blur[sung]) brush.setMaskFilter(stroke->blur[sung]);
    paint(stroke->phasePath(sung), stroke->before, stroke->after);
    if (stroke->blur[sung]) brush.setMaskFilter(nullptr);
}

void paintRubyCell(SkCanvas& canvas, SkPaint& brush, const ResolvedCell& cell, bool after, float opacity,
                   const std::array<sk_sp<SkShader>, 3>& shaders) {
    for (int layer = 0; layer < 3; ++layer)
        paintRubyLayer(canvas, brush, cell, layer, after, [=](auto before, auto sung) { return after ? sung : before; },
                       opacity, shaders[layer]);
}

// Protected ruby rings scale with the glyph. Opaque outlines keep their width.
std::optional<ResolvedCell> posedUnit(const ResolvedCell& cell, const CharacterTransformState& transform) {
    if (!transform.transformed) return std::nullopt;
    ResolvedCell visual = cell;
    visual.path = cell.path.makeTransform(transform.matrix);
    for (auto* layer : {&visual.outline, &visual.outerOutline}) {
        if (*layer) {
            auto& outline = **layer;
            const auto pose = [&](const SkPath& path, float width) {
                return outline.protectBody ? path.makeTransform(transform.matrix)
                                           : prepareOutlinePath(visual.path, width, layer == &visual.outline);
            };
            outline.path = pose(outline.path, outline.width);
            if (auto& thin = outline.narrow; thin && thin->width > 0)
                thin->path = pose(thin->path, thin->width);
        }
    }
    return visual;
}

float singingFront(const ResolvedCell& cell, int timeMs, float originX, const SkRect& ink, bool rtl = false) {
    const float progress = cell.wipePoints.empty()
        ? float(timeMs - cell.startMs) / (cell.endMs - cell.startMs)
        : krok::subtitle::native::effects::wipePositionAt(cell.wipePoints, timeMs);
    return transformedWipeEdge(originX, ink.left(), ink.right(), progress, cell.pivot.wipePad, rtl);
}

CharacterTransformState readingExit(const UtopiaTransition& exit, const ResolvedCell& cell, int time, int done) {
    auto pivot = cell.pivot;
    // The reading layout retains its visual center separately from its left edge.
    pivot.layoutRight = 2 * pivot.layoutRight - pivot.layoutLeft;
    return exit.at(time, 0, 0, 0, done, pivot, {}, cell.startMs, cell.endMs);
}

CharacterTransformState readingMotion(const ResolvedCell& cell, int time, const SingingScale& scale,
                                      const UtopiaTransition* exit, int followingDone, std::optional<float> entryScale) {
    if (exit) return readingExit(*exit, cell, time, followingDone);
    if (!entryScale) return scale.at(time, cell.startMs, cell.endMs, cell.pivot);
    CharacterTransformState transform;
    transform.transformed = *entryScale != 1.f;
    // Like the GPU, a zoom pulse line scales its entry around the glyph centre.
    if (scale.zoomPulse)
        transform.matrix.setScale(*entryScale, *entryScale,
                                  (cell.pivot.layoutLeft + cell.pivot.layoutRight) * .5f, cell.pivot.centerY);
    else
        transform.matrix = UtopiaTransition::entryScaleMatrix(cell.pivot, *entryScale);
    return transform;
}

SkMatrix readingDrip(const ResolvedCell& cell, const SkMatrix& pose) {
    const float shear = pose.getSkewY();
    return SkMatrix::MakeAll(1, 0, 0, shear, 1, -shear * cell.pivot.layoutRight, 0, 0, 1);
}

}

PreparedWipeGroup::PreparedWipeGroup(const ResolvedRubyGroup& group, bool noWipe, bool vertical,
                                     std::optional<std::size_t> glowOffset)
    : cells_(group.cells), shadow_(group.shadow), cellShadows_(group.cellShadows),
      glowOffset_(glowOffset), fadeOwner_(group.fadeOwner), puddingSpan_(group.puddingSpan), roleSpan_(group.roleSpan),
      utopiaExitOwner_(group.utopiaExitOwner),
      noWipe_(noWipe), vertical_(vertical), rightToLeft_(group.rightToLeft),
      spinPivot_(group.spinPivot), affine_(group.affine), lower_(group.lower),
      drip_(group.drip),
      fillGradients_(group.fillGradients), fillImages_(group.fillImages),
      outlineGradients_(group.outlineGradients), outerOutlineGradients_(group.outerOutlineGradients),
      scanlineGradients_(group.scanlineGradients),
      outlineImages_(group.outlineImages), outerOutlineImages_(group.outerOutlineImages),
      fillMaterials_(group.fillMaterials), outlineMaterials_(group.outlineMaterials),
      outerOutlineMaterials_(group.outerOutlineMaterials),
      cellPaints_(group.cellPaints),
      wipeFeather_(std::isfinite(group.wipeFeather) ? std::max(group.wipeFeather, 0.f) : 0.f) {
    if (cells_.empty() || cells_.size() > 4096) throw std::runtime_error("Skia 注音组单元数量无效");
    // Ink is resolved once from the reading's style owner, never per mora.
    noWipe_ = cells_.front().roleNoWipe.value_or(noWipe_);
    wipeFeather_ = cells_.front().roleFeather.value_or(wipeFeather_);
    if (!cellShadows_.empty() && cellShadows_.size() != cells_.size())
        throw std::runtime_error("Skia 注音阴影单元数量无效");
    int previousEnd = -172800000;
    bounds_ = SkRect::MakeEmpty();
    for (const auto& cell : cells_) {
        if (!cell.path.isFinite() || !std::isfinite(cell.left) || !std::isfinite(cell.right)
            || cell.right < cell.left || cell.startMs < previousEnd || cell.endMs < cell.startMs
            || cell.endMs > 172800000
            || cell.before != cells_.front().before || cell.after != cells_.front().after)
            throw std::runtime_error("Skia 注音组几何、时钟或配色无效");
        if (vertical_ && (!std::isfinite(cell.top) || !std::isfinite(cell.bottom) || cell.bottom <= cell.top))
            throw std::runtime_error("Skia 竖排注音走字范围无效");
        if (!cell.wipePoints.empty() && (cell.wipePoints.size() != 2
            || cell.wipePoints.front().timeMs != cell.startMs || cell.wipePoints.front().position != 0
            || cell.wipePoints.back().timeMs != cell.endMs || !std::isfinite(cell.wipePoints.back().position)
            || cell.wipePoints.back().position < 0 || cell.wipePoints.back().position > 1))
            throw std::runtime_error("Skia 注音组重叠终点无效");
        phaseOutlines_ |= hasPhaseOutlines(cell) || (cell.outline && cell.outline->blurPad > 0)
            || (cell.outerOutline && cell.outerOutline->blurPad > 0);
        previousEnd = cell.endMs;
        bounds_.join(cell.path.getBounds());
    }
}

SkMatrix PreparedWipeGroup::spinMatrix(const CharacterTransformState& owner) const {
    if (!spinPivot_ || !owner.transformed || owner.opacity <= 0.f) return SkMatrix::I();
    const float scale = owner.matrix.getScaleX(), shear = owner.matrix.getSkewY();
    const auto [x, y] = *spinPivot_;
    return SkMatrix::MakeAll(scale, 0, x * (1.f - scale),
                             shear, scale, y * (1.f - scale) - shear * x, 0, 0, 1);
}

sk_sp<SkShader> PreparedWipeGroup::fillShader(const SkCanvas& canvas, bool after, int timeMs) const {
    if (fillImages_[after]) return fillImages_[after].shaderAt(canvas.getTotalMatrix());
    if (fillMaterials_[after]) return fillMaterials_[after].shaderAt(timeMs);
    return fillGradients_[after];
}

std::array<sk_sp<SkShader>, 3> PreparedWipeGroup::layerShaders(const SkCanvas& canvas, bool after, int timeMs) const {
    const auto pick = [&](const std::array<ImageFill, 2>& images, const std::array<MaterialPaint, 2>& materials,
                          const std::array<sk_sp<SkShader>, 2>& gradients) {
        if (images[after]) return images[after].shaderAt(canvas.getTotalMatrix());
        if (materials[after]) return materials[after].shaderAt(timeMs);
        return gradients[after];
    };
    return {pick(outerOutlineImages_, outerOutlineMaterials_, outerOutlineGradients_),
            pick(outlineImages_, outlineMaterials_, outlineGradients_),
            fillShader(canvas, after, timeMs)};
}

std::array<sk_sp<SkShader>, 3> PreparedWipeGroup::cellShaders(const SkCanvas& canvas, std::size_t index,
                                                              bool after, int timeMs,
                                                              const std::array<sk_sp<SkShader>, 3>& shared,
                                                              const SkMatrix* pose) const {
    // Reuse the group's phase shaders. Only moving units need a local matrix.
    const auto sharedLayer = [&](int layer, const MaterialPaint& material) {
        return poseGlyphShader(shared[layer], bool(material), pose);
    };
    if (index >= cellPaints_.size()) {
        if (!pose || pose->isIdentity()) return shared;
        return {sharedLayer(0, outerOutlineMaterials_[after]), sharedLayer(1, outlineMaterials_[after]),
                sharedLayer(2, fillMaterials_[after])};
    }
    const auto& paint = cellPaints_[index];
    const auto pick = [&](const ImageFill& image, const MaterialPaint& material,
                          const sk_sp<SkShader>& gradient, const MaterialPaint& base, int layer) {
        if (image) return image.shaderAt(canvas.getTotalMatrix());
        if (material) return poseGlyphShader(material.shaderAt(timeMs), true, pose);
        return gradient ? poseGlyphShader(gradient, paint.glyphSpace[layer][after], pose) : sharedLayer(layer, base);
    };
    return {
        pick(paint.images.outer[after], paint.materials.outer[after], paint.outerGradients[after], outerOutlineMaterials_[after], 0),
        pick(paint.images.outline[after], paint.materials.outline[after], paint.outlineGradients[after], outlineMaterials_[after], 1),
        pick(paint.images.body[after], paint.materials.body[after], paint.gradients[after], fillMaterials_[after], 2),
    };
}

void PreparedWipeGroup::drawSinging(SkCanvas& canvas, int timeMs, const SingingScale& scale,
                                   float originX, bool afterVisible, float opacity, float viewportHeight,
                                   const UtopiaTransition* exit, int followingDone, std::optional<float> entryScale) const {
    SkPaint paint;
    paint.setAntiAlias(true);
    std::vector<std::optional<ResolvedCell>> animated(cells_.size());
    std::vector<SkMatrix> poses(cells_.size(), SkMatrix::I());
    float exitOpacity = 1.f;
    for (std::size_t index = 0; index < cells_.size(); ++index) {
        const auto& cell = cells_[index];
        if (cell.path.isEmpty()) continue;
        const auto transform = readingMotion(cell, timeMs, scale, exit, followingDone, entryScale);
        exitOpacity = transform.opacity;
        if (exitOpacity <= 0.f) return;
        animated[index] = posedUnit(cell, transform);
        if (animated[index]) poses[index] = transform.matrix;
    }
    for (bool after : {false, true}) {
        if (after && !afterVisible) break;
        const auto shaders = layerShaders(canvas, after, timeMs);
        for (std::size_t index = 0; index < cells_.size(); ++index) {
            const auto& cell = animated[index] ? *animated[index] : cells_[index];
            if (cell.path.isEmpty()) continue;
            const bool before = timeMs <= cell.startMs;
            const bool complete = !before && timeMs >= cell.endMs;
            if (after ? before : complete) continue;
            SkAutoCanvasRestore restore(&canvas, !before && !complete);
            if (!before && !complete) {
                const auto ink = cell.path.computeTightBounds();
                const float edge = exit ? transformedWipeEdge(originX, ink.left(), ink.right(), 1.f, cell.pivot.wipePad)
                                        : singingFront(cell, timeMs, originX, ink, rightToLeft_);
                const auto clip = after != rightToLeft_ ? SkRect::MakeLTRB(-1e6f, -1e6f, edge, 1e6f)
                                                       : SkRect::MakeLTRB(edge, -1e6f, 1e6f, 1e6f);
                clipViewportWipe(canvas, clip, viewportHeight);
            }
            paintRubyCell(canvas, paint, cell, after, opacity * exitOpacity,
                          cellShaders(canvas, index, after, timeMs, shaders, &poses[index]));
            drawStrokeFlash(canvas, cell.path, timeMs - cell.startMs, cell.strokeFlashWidth,
                            opacity * exitOpacity * cell.strokeFlashStrength, cell.strokeFlashColor);
        }
    }
}

void PreparedWipeGroup::drawGlowSource(SkCanvas& canvas, const PreparedGlow& glow, int timeMs, bool after,
                                      const SingingScale& scale, float originX, float opacity,
                                      const UtopiaTransition* exit, int followingDone,
                                      std::optional<float> entryScale) const {
    if (!glowOffset_ || bounds_.isEmpty() || opacity <= 0) return;
    // An entry-scaled reading glows from its posed path, like its body.
    if (((scale.active || entryScale) && !vertical_) || exit) {
        for (std::size_t index = 0; index < cells_.size(); ++index) {
            const auto& cell = cells_[index];
            const bool before = timeMs <= cell.startMs;
            const bool complete = !before && timeMs >= cell.endMs;
            if (cell.path.isEmpty() || (after ? before : complete)) continue;
            const auto transform = readingMotion(cell, timeMs, scale, exit, followingDone, entryScale);
            if (transform.opacity <= 0.f) continue;
            std::optional<SkPath> posed;
            if (transform.transformed) posed = cell.path.makeTransform(transform.matrix);
            std::optional<float> edge;
            if (!before && !complete) {
                const auto ink = (posed ? *posed : cell.path).computeTightBounds();
                edge = exit ? transformedWipeEdge(originX, ink.left(), ink.right(), 1.f, cell.pivot.wipePad)
                            : singingFront(cell, timeMs, originX, ink, rightToLeft_);
            }
            glow.drawCell(canvas, *glowOffset_ + index, after, edge, posed ? &*posed : nullptr,
                          opacity * transform.opacity, false, rightToLeft_, entryScale && opacity < .125f,
                          transform.transformed ? &transform.matrix : nullptr);
        }
        return;
    }
    const bool before = std::ranges::all_of(cells_, [=](const auto& cell) { return timeMs <= cell.startMs; });
    const bool complete = !before && lineWipeComplete(cells_, timeMs);
    if (after ? before : complete) return;
    const auto edge = before || complete ? std::nullopt : std::optional(frontAt(timeMs, wipeStart()));
    for (std::size_t i = 0; i < cells_.size(); ++i) {
        const auto& cell = cells_[i];
        const auto transform = scale.at(timeMs, cell.startMs, cell.endMs, cell.pivot);
        const auto posed = transform.transformed ? std::optional(cell.path.makeTransform(transform.matrix)) : std::nullopt;
        glow.drawCell(canvas, *glowOffset_ + i, after, edge, posed ? &*posed : nullptr, opacity, vertical_, rightToLeft_,
                      false, transform.transformed ? &transform.matrix : nullptr);
    }
}

void PreparedWipeGroup::compositeTransformedGlow(SkCanvas& canvas, const PreparedGlow& glow, int timeMs, bool after,
                                                float opacity, const SkMatrix& pose) const {
    if (!glowOffset_ || bounds_.isEmpty() || opacity <= 0) return;
    const bool before = timeMs <= cells_.front().startMs;
    const bool complete = !before && lineWipeComplete(cells_, timeMs);
    if (after ? before : complete) return;
    const auto edge = before || complete ? std::nullopt : std::optional(frontAt(timeMs, bounds_.left()));
    // compositeTransformedCell joins both colors before the shared blur.
    if (edge && !after && glow.visible(true)) return;
    for (std::size_t index = 0; index < cells_.size(); ++index) {
        const auto matrix = drip_ ? readingDrip(cells_[index], pose) : pose;
        glow.compositeTransformedCell(canvas, *glowOffset_ + index, after, edge, matrix, opacity);
    }
}

SkMatrix PreparedWipeGroup::unitPose(const ResolvedCell& cell, const SkMatrix& pose,
                                    std::optional<SkPoint> ownerPivot) const {
    // A drip warps readings outside the geometry window; a geometry phase on the
    // same line moves each reading around its own pivot instead.
    if (drip_ && !ownerPivot) return readingDrip(cell, pose);
    auto unit = pose;
    if (affine_ && ownerPivot) {
        // The same affine motion acts around each reading's own
        // pivot, shifted by the host's translation. Utopia singing
        // replaces layoutLeft with its scale origin; layoutRight
        // keeps the unit's layout center (zoom lines never pose).
        const SkPoint own = cell.affinePivot ? *cell.affinePivot : SkPoint{cell.pivot.layoutRight, cell.pivot.centerY};
        const SkVector delta{own.x() - ownerPivot->x(), own.y() - ownerPivot->y()};
        const auto mapped = pose.mapVector(delta.x(), delta.y());
        unit.postTranslate(delta.x() - mapped.x(), delta.y() - mapped.y());
    }
    return unit;
}

void PreparedWipeGroup::drawShadow(SkCanvas& canvas, int timeMs, const SingingScale& scale,
                                   float originX, const ReadingMotion& motion) const {
    if ((!shadow_.before.enabled && !shadow_.after.enabled) || bounds_.isEmpty() || motion.opacity <= 0.f) return;
    const float edge = frontAt(timeMs, wipeStart());
    const bool complete = lineWipeComplete(cells_, timeMs);
    const bool posed = !motion.pose.isIdentity();
    const bool singing = (scale.active || motion.entryScale || motion.exit) && !vertical_;
    if (!singing && !posed && motion.opacity >= 1.f && !(scale.active && vertical_)) {
        shadow_.drawAt(canvas, cells_, bounds_, timeMs, edge, complete, vertical_, rightToLeft_, noWipe_,
                       1.f, cellShadows_, true);
        return;
    }
    // The shadow takes the pose and opacity its reading is drawn with.
    shadow_.drawAnimated(canvas, cells_, timeMs, [&](std::size_t index) {
        const auto& cell = cells_[index];
        auto transform = posed ? CharacterTransformState{1.f, unitPose(cell, motion.pose, motion.ownerPivot), true}
            : singing ? readingMotion(cell, timeMs, scale, motion.exit, motion.followingDone, motion.entryScale)
            : scale.at(timeMs, cell.startMs, cell.endMs, cell.pivot);
        transform.opacity *= motion.opacity;
        const auto phase = motion.exit ? ShadowPhase::After : horizontalShadowPhase(cell, timeMs, noWipe_);
        const bool before = vertical_ ? timeMs <= cell.startMs : phase == ShadowPhase::Before;
        const bool wiping = vertical_ ? (!before && timeMs < cell.endMs) : phase == ShadowPhase::Wiping;
        std::optional<float> clip;
        // A leaving reading is fully sung, so its shadow is unclipped.
        if (!motion.exit && wiping) {
            clip = vertical_ ? wipeCoordinate(cell, timeMs, rightToLeft_, true)
                : singing ? singingFront(cell, timeMs, originX, transform.matrix.mapRect(cell.path.computeTightBounds()),
                                         rightToLeft_)
                : wipeCoordinate(cell, timeMs, rightToLeft_, false, noWipe_);
        }
        return StaticShadow::WipePose{transform, before && !motion.exit, clip};
    }, vertical_, rightToLeft_, cellShadows_);
}

float PreparedWipeGroup::wipeStart() const {
    if (vertical_) return bounds_.top();
    return rightToLeft_ ? bounds_.right() : bounds_.left();
}

void PreparedWipeGroup::drawUtopiaExit(SkCanvas& canvas, int timeMs, int followingDone,
                                       const UtopiaTransition& transition, float originX, float viewportHeight) const {
    drawSinging(canvas, timeMs, {}, originX, true, 1.f, viewportHeight, &transition, followingDone);
}

float PreparedWipeGroup::frontAt(int timeMs, float startEdge) const {
    float edge = startEdge;
    for (const auto& cell : cells_) {
        if (timeMs < cell.startMs) break;
        const float progress = noWipe_ ? (timeMs >= cell.endMs ? 1.f : 0.f)
            : timeMs <= cell.startMs ? 0.f : (timeMs >= cell.endMs ? 1.f
            : float(timeMs - cell.startMs) / float(cell.endMs - cell.startMs));
        const float endpoint = cell.wipePoints.empty() ? 1.f : cell.wipePoints.back().position;
        const float low = vertical_ ? cell.top : cell.left;
        const float high = vertical_ ? cell.bottom : cell.right;
        const float width = (high - low) * (progress * endpoint);
        edge = rightToLeft_ ? high - width : low + width;
        if (timeMs <= cell.endMs) break;
    }
    return edge;
}

void PreparedWipeGroup::drawScanline(SkCanvas& canvas, const ScanlineBand& band, int timeMs,
                                     const SingingScale& scale, float originX) const {
    if (bounds_.isEmpty()) return;
    const float bandAlpha = band.alphaAt(timeMs);
    if (bandAlpha <= 0.f) return;
    const float pad = std::max(shadow_.outlineWidth + shadow_.secondaryWidth, 2.f) + 4.f;
    const float inkStart = vertical_ ? bounds_.top() : bounds_.left();
    const float inkEnd = vertical_ ? bounds_.bottom() : bounds_.right();
    // ScanlineBand::drawSlices composes each phase in a layer and applies the
    // blend mode and band alpha to that layer.
    SkPaint brush;
    brush.setAntiAlias(true);
    if (scale.active) {
        // Utopia singing: each unit inside its open wipe window carries its own
        // band at the posed unit's front, as the existing GPU's ruby pass does.
        for (const auto& source : cells_) {
            if (source.path.isEmpty() || !(source.startMs < timeMs && timeMs < source.endMs)) continue;
            const auto posed = posedUnit(source, scale.at(timeMs, source.startMs, source.endMs, source.pivot));
            const auto& cell = posed ? *posed : source;
            const float edge = vertical_ ? wipeCoordinate(source, timeMs, rightToLeft_, true)
                                        : singingFront(cell, timeMs, originX, cell.path.computeTightBounds(), rightToLeft_);
            if (edge + band.halfWidth <= inkStart - pad || edge - band.halfWidth >= inkEnd + pad)
                continue;
            band.drawSlices(canvas, edge, [&](SkCanvas& target, int layer, bool after, float opacity) {
                paintRubyLayer(target, brush, cell, layer, after,
                    [&](auto before, auto sung) { return band.paint.shade(before, sung, after); },
                    opacity, scanlineGradients_[layer][after]);
            }, bandAlpha);
        }
        return;
    }
    const float front = frontAt(timeMs, inkStart);
    if (front + band.halfWidth <= inkStart - pad || front - band.halfWidth >= inkEnd + pad) return;
    for (const auto& cell : cells_) {
        if (cell.path.isEmpty() || !ScanlineBand::sweeping(cell, timeMs)) continue;
        band.drawSlices(canvas, front, [&](SkCanvas& target, int layer, bool after, float opacity) {
            paintRubyLayer(target, brush, cell, layer, after,
                [&](auto before, auto sung) { return band.paint.shade(before, sung, after); },
                opacity, scanlineGradients_[layer][after]);
        }, bandAlpha);
    }
}

void PreparedWipeGroup::draw(SkCanvas& canvas, int timeMs, const SingingScale& scale, float originX,
                             float opacity, float viewportHeight, const SkMatrix& pose, std::optional<SkPoint> ownerPivot,
                             std::optional<float> entryScale) const {
    if (bounds_.isEmpty() || opacity <= 0) return;
    const float startEdge = wipeStart();
    const float edge = frontAt(timeMs, startEdge);
    const bool revealed = rightToLeft_ ? edge < startEdge : edge > startEdge;
    if ((scale.active || entryScale) && !vertical_) {
        drawSinging(canvas, timeMs, scale, originX, revealed, opacity, viewportHeight, nullptr, 0, entryScale);
        return;
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    const auto draw = [&](bool after) {
        const auto shaders = layerShaders(canvas, after, timeMs);
        for (std::size_t index = 0; index < cells_.size(); ++index) {
            const auto& cell = cells_[index];
            const auto singing = scale.at(timeMs, cell.startMs, cell.endMs, cell.pivot);
            if (pose.isIdentity()) {
                const auto posed = posedUnit(cell, singing);
                const auto cellShader = cellShaders(canvas, index, after, timeMs, shaders,
                                                    posed ? &singing.matrix : nullptr);
                paintRubyCell(canvas, paint, posed ? *posed : cell, after, opacity, cellShader);
                drawStrokeFlash(canvas, (posed ? *posed : cell).path, timeMs - cell.startMs, cell.strokeFlashWidth,
                                opacity * cell.strokeFlashStrength, cell.strokeFlashColor);
            } else {
                const auto unit = unitPose(cell, pose, ownerPivot);
                const auto posed = posedUnit(cell, {opacity, unit, true});
                const auto cellShader = cellShaders(canvas, index, after, timeMs, shaders, &unit);
                paintRubyCell(canvas, paint, *posed, after, opacity, cellShader);
                drawStrokeFlash(canvas, (*posed).path, timeMs - cell.startMs, cell.strokeFlashWidth,
                                opacity * cell.strokeFlashStrength, cell.strokeFlashColor);
            }
        }
    };
    const bool before = std::all_of(cells_.begin(), cells_.end(), [&](const auto& c) { return timeMs <= c.startMs; });
    const bool complete = lineWipeComplete(cells_, timeMs);
    const auto clip = [&](bool after) {
        const bool clipLow = after != rightToLeft_;
        const float low = clipLow ? -1e6f : edge;
        const float high = clipLow ? edge : 1e6f;
        clipViewportWipe(canvas, vertical_ ? SkRect::MakeLTRB(-1e6f, low, 1e6f, high)
                                           : SkRect::MakeLTRB(low, -1e6f, high, 1e6f),
                         viewportHeight);
    };
    if (before) {
        draw(false);
        // D2D's no-wipe endpoint is already 1 at an initial zero-duration
        // unit. Its Before stack is uncut, and the After stack is also drawn
        // through that endpoint (or uncut if the whole group is complete).
        // This singular boundary intentionally preserves that alpha overlap.
        if (noWipe_ && cells_.front().startMs == cells_.front().endMs
            && timeMs == cells_.front().startMs && revealed) {
            canvas.save();
            if (!complete)
                clip(true);
            draw(true);
            canvas.restore();
        }
        return;
    }
    if (complete) { draw(true); return; }
    if (wipeFeather_ > 0.f && !noWipe_) {
        const float endEdge = vertical_ ? bounds_.bottom() : (rightToLeft_ ? bounds_.left() : bounds_.right());
        const float distStart = std::abs(edge - startEdge);
        const float distEnd = std::abs(endEdge - edge);
        const float effHalf = std::clamp(std::min({wipeFeather_ * 0.5f, distStart, distEnd}), 0.f, wipeFeather_ * 0.5f);
        if (effHalf > 0.25f) {
            float outlinePad = 4.f;
            for (const auto& cell : cells_) {
                if (cell.outline) outlinePad = std::max(outlinePad, cell.outline->width + cell.outline->blurPad + 4.f);
                if (cell.outerOutline) outlinePad = std::max(outlinePad, cell.outerOutline->width + cell.outerOutline->blurPad + 4.f);
            }
            const SkRect layerBounds = bounds_.makeOutset(outlinePad, outlinePad);
            SkAutoCanvasRestore outerRestore(&canvas, false);
            canvas.saveLayer(&layerBounds, nullptr);
            {
                SkAutoCanvasRestore r0(&canvas, false);
                canvas.saveLayer(&layerBounds, nullptr);
                draw(false);
                applyWipeFeatherMask(canvas, layerBounds, edge, effHalf, false, vertical_, rightToLeft_);
            }
            {
                SkPaint plusPaint;
                plusPaint.setBlendMode(SkBlendMode::kPlus);
                SkAutoCanvasRestore r1(&canvas, false);
                canvas.saveLayer(&layerBounds, &plusPaint);
                draw(true);
                applyWipeFeatherMask(canvas, layerBounds, edge, effHalf, true, vertical_, rightToLeft_);
            }
            return;
        }
    }
    const auto matrix = canvas.getTotalMatrix();
    if (!phaseOutlines_ && revealed && pose.isIdentity() && !scale.active && matrix.isTranslate() && opacity == 1.f) {
        const auto cut = localWipeEdge(matrix, edge, vertical_);
        const auto first = layerShaders(canvas, false, timeMs);
        const auto last = layerShaders(canvas, true, timeMs);
        for (std::size_t index = 0; index < cells_.size(); ++index) {
            const auto& cell = cells_[index];
            const auto beforePaint = cellShaders(canvas, index, false, timeMs, first, nullptr);
            const auto afterPaint = cellShaders(canvas, index, true, timeMs, last, nullptr);
            const auto split = [&](int layer, const auto& part) {
                auto splitPaint = hardWipePaint(part.path.getBounds(), cut, vertical_, rightToLeft_,
                    beforePaint[layer], part.before, afterPaint[layer], part.after);
                paintRubyLayer(canvas, paint, cell, layer, splitPaint.sung, [&](auto a, auto b) { return splitPaint.sung ? b : a; },
                               opacity, std::move(splitPaint.shader));
            };
            if (cell.outerOutline) split(0, *cell.outerOutline);
            if (cell.outline) split(1, *cell.outline);
            split(2, cell);
            drawStrokeFlash(canvas, cell.path, timeMs - cell.startMs, cell.strokeFlashWidth,
                            cell.strokeFlashStrength, cell.strokeFlashColor);
        }
        return;
    }
    // Completed groups release the wipe clip so overhangs stay fully sung.
    canvas.save();
    clip(false);
    draw(false);
    canvas.restore();
    if (revealed) {
        canvas.save();
        clip(true);
        draw(true);
        canvas.restore();
    }
}
}
