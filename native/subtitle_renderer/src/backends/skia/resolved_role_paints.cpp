#include "resolved_role_paints.h"
#include "image_fill_cache.h"
#include "scene_input.h"
#include "../../model/render_scene.h"
#include "../../model/text_line.h"
#include "../../model/text_style.h"
#include "../render_backend.h"
#include "../text_semantics.h"
#include "core/resolved_scene.h"
#include <QtCore/QJsonArray>
#include <QtCore/QJsonObject>
#include <algorithm>
#include <cmath>

namespace krok::subtitle::native {
void splitLatinOutlineStyles(RenderScene& scene, bool primary, bool secondary) {
    // Match the GPU style projection: distinct script stroke widths also
    // partition role gradient domains and phase masks for glow.
    std::vector<int> roleVariants(scene.charStyles.size(), -1);
    for (std::size_t lineIndex = 0; lineIndex < scene.lines.size(); ++lineIndex) {
        int lineVariant = -1;
        const auto& lineStyle = scene.lineStyles[lineIndex];
        for (auto& cell : scene.lines[lineIndex].chars) {
            if (cell.vectorGlyph || cell.bitmapGuide || !isLatinText(cell.text)) continue;
            const int role = cell.styleIndex;
            const auto& style = role < 0 ? lineStyle : scene.charStyles[role];
            const bool first = primary && style.latinStrokeWidth != style.strokeWidth;
            const bool second = secondary && style.latinStroke2Width != style.stroke2Width;
            if (!first && !second) continue;
            auto& variant = role < 0 ? lineVariant : roleVariants[role];
            if (variant < 0) {
                auto latin = style;
                if (first) latin.strokeWidth = latin.latinStrokeWidth;
                if (second) latin.stroke2Width = latin.latinStroke2Width;
                variant = int(scene.charStyles.size());
                scene.charStyles.push_back(std::move(latin));
            }
            cell.styleIndex = variant;
        }
    }
}

const SkRect& RolePaintBounds::forRole(int role) const {
    const auto it = roles.find(role);
    return it == roles.end() ? line : it->second.ink;
}

const SkRect& RolePaintBounds::forBodyPaint(int role) const {
    const auto it = roles.find(role);
    return it == roles.end() ? line : it->second.combinedInk;
}

const SkRect& RolePaintBounds::forReadingPaint(int role, ReadingPaintDomain domain) const {
    const auto it = roles.find(role);
    if (it == roles.end()) return line;
    if (domain == ReadingPaintDomain::Upper) return it->second.rubyInk;
    if (domain == ReadingPaintDomain::Lower) return it->second.lowerInk;
    return it->second.combinedInk;
}

ReadingPaintDomain readingPaintDomain(const QJsonObject& group, const TextStyle& roleStyle) {
    if (!group.value("lower").toBool())
        return roleStyle.rubyColorsFollowMain ? ReadingPaintDomain::Body : ReadingPaintDomain::Upper;
    const auto domain = group.value("lower_paint_domain").toString();
    if (domain == "body") return ReadingPaintDomain::Body;
    if (domain == "upper") return ReadingPaintDomain::Upper;
    if (domain == "lower") return ReadingPaintDomain::Lower;
    throw BackendError("Skia 下方注音缺少有效的整行绘制范围");
}

std::optional<int> RolePaintBounds::leftmostRole() const {
    const auto first = std::ranges::min_element(roles, {}, [](const auto& item) { return item.second.ink.left(); });
    return first == roles.end() ? std::nullopt : std::optional(first->first);
}

RolePaintBounds collectRolePaintBounds(const ::subtitle::skia::ResolvedLine& line, const TextLine& source,
                                      const TextStyle& base, std::span<const TextStyle> styles, float scale,
                                      bool includeBitmaps, bool includeUndecoratedBitmaps) {
    RolePaintBounds bounds;
    for (std::size_t index = 0; index < line.cells.size(); ++index) {
        const auto& cell = line.cells[index];
        const int role = source.chars[index].styleIndex;
        if (cell.path.isEmpty()) {
            // Bitmap guides participate in the role's horizontal paint span.
            const auto& guide = source.chars[index].bitmapGuide;
            if (includeBitmaps && cell.bitmap && (includeUndecoratedBitmaps || !guide || !guide->noDecor))
                bounds.roles[role].ink.join(cell.bitmap->box);
            continue;
        }
        const auto& look = role < 0 ? base : styles[role];
        const auto ink = cell.path.computeTightBounds();
        bounds.roles[role].ink.join(ink);
        bounds.line.join(ink);
        bounds.outlinePad = std::max(bounds.outlinePad,
            ::subtitle::skia::outlineVisualPad(look.strokeWidth, look.stroke2Width, scale));
    }
    for (auto& [role, domain] : bounds.roles) {
        domain.combinedInk = domain.ink;
    }
    return bounds;
}

void joinRubyPaintBounds(RolePaintBounds& bounds, const QJsonObject& source, const TextLine& line,
                         const TextStyle& base, std::span<const TextStyle> styles, double dpr) {
    const auto groups = source.value(QStringLiteral("ruby_groups")).toArray();
    for (const auto& groupVal : groups) {
        const auto group = groupVal.toObject();
        const int styleCell = group.value(QStringLiteral("style_cell")).toInt(-1);
        const int role = (styleCell >= 0 && styleCell < int(line.chars.size()))
            ? line.chars[styleCell].styleIndex : -1;
        const auto paintDomain = readingPaintDomain(group, role < 0 ? base : styles[role]);
        auto& domain = bounds.roles[role];
        auto& readingInk = paintDomain == ReadingPaintDomain::Body ? domain.combinedInk
            : paintDomain == ReadingPaintDomain::Upper ? domain.rubyInk : domain.lowerInk;
        const auto units = group.value(QStringLiteral("units")).toArray();
        for (const auto& unitVal : units) {
            const auto unit = unitVal.toObject();
            const auto inkArr = unit.value(QStringLiteral("metrics")).toObject().value(QStringLiteral("ink")).toArray();
            if (inkArr.size() != 4) continue;
            const double x = unit.value(QStringLiteral("origin_x")).toDouble();
            const double y = unit.value(QStringLiteral("baseline_y")).toDouble();
            const double l = inkArr[0].toDouble(), t = inkArr[1].toDouble();
            const double r = inkArr[2].toDouble(), b = inkArr[3].toDouble();
            if (!(l < r && t < b)) continue;
            SkRect rect = SkRect::MakeLTRB(float((x + l) * dpr), float((y + t) * dpr),
                                           float((x + r) * dpr), float((y + b) * dpr));
            if (unit.contains(QStringLiteral("wipe_top")) && unit.contains(QStringLiteral("wipe_bottom"))) {
                const double wt = unit.value(QStringLiteral("wipe_top")).toDouble();
                const double wb = unit.value(QStringLiteral("wipe_bottom")).toDouble();
                if (std::isfinite(wt) && std::isfinite(wb) && wb > wt) {
                    rect.fTop = float(wt * dpr);
                    rect.fBottom = float(wb * dpr);
                }
            }
            readingInk.join(rect);
        }
    }
}

void resolveRoleBodyPaints(::subtitle::skia::ResolvedLine& line, const TextLine& source, const TextStyle& base,
                          const RenderScene& scene, RolePaintBounds& bounds, SkiaImageFillCache& images,
                          bool outlineGradients, bool outlinePaints, const SkRect& canvasBounds) {
    const auto& styles = scene.charStyles;
    const float scale = scene.layoutReferenceScale;
    const auto isGlyphGradient = [](const PaintStyle& paint) {
        return isGradientMode(paint.mode) && paint.gradientSpace == "glyph";
    };
    const auto isGlyphMaterial = [](const PaintStyle& paint) {
        return isMaterialMode(paint.mode) && paint.gradientSpace == "glyph";
    };
    const auto isGlyphDomain = [&](const PaintStyle& paint) {
        return isGlyphGradient(paint) || isGlyphMaterial(paint);
    };
    const auto prepareScanline = [&](::subtitle::skia::BodyPaint& prepared, const TextStyle& look,
                                     const SkRect& ink, float pad, bool glyph) {
        if (!line.scanline.enabled) return;
        const PaintStyle* layers[]{&look.beforeStroke2Paint, &look.afterStroke2Paint,
                                  &look.beforeStrokePaint, &look.afterStrokePaint,
                                  &look.beforeFillPaint, &look.afterFillPaint};
        for (int layer = 0; layer < 3; ++layer)
            for (int phase = 0; phase < 2; ++phase) {
                const auto& sourcePaint = *layers[2 * layer + line.scanline.paint.sourceAfter(phase)];
                if (isGlyphGradient(sourcePaint) != glyph) continue;
                prepared.scanlineGradients[layer][phase] = ::subtitle::skia::scanlineGradient(
                    sourcePaint, ink, pad, line.scanline.paint, canvasBounds);
                prepared.glyphScanline[layer][phase] = glyph && prepared.scanlineGradients[layer][phase];
            }
    };
    std::map<int, ::subtitle::skia::BodyPaint> glyphBasePaints;
    for (auto& [role, domain] : bounds.roles) {
        const auto& look = role < 0 ? base : styles[role];
        const auto needsPaint = [](const PaintStyle& before, const PaintStyle& after) {
            return before.mode != "solid" || after.mode != "solid";
        };
        const bool outline = look.strokeWidth > 0 && needsPaint(look.beforeStrokePaint, look.afterStrokePaint);
        const bool outer = look.stroke2Width > 0 && needsPaint(look.beforeStroke2Paint, look.afterStroke2Paint);
        if (!needsPaint(look.beforeFillPaint, look.afterFillPaint) && !outline && !outer) continue;
        const bool hasGlyphSpace = isGlyphDomain(look.beforeFillPaint) || isGlyphDomain(look.afterFillPaint)
            || (outline && (isGlyphDomain(look.beforeStrokePaint) || isGlyphDomain(look.afterStrokePaint)))
            || (outer && (isGlyphDomain(look.beforeStroke2Paint) || isGlyphDomain(look.afterStroke2Paint)));
        ::subtitle::skia::BodyPaint prepared;
        const auto& roleInk = bounds.forBodyPaint(role);
        const auto prepare = [&](const PaintStyle& paint, ::subtitle::skia::ImageFill& image,
                                   ::subtitle::skia::MaterialPaint& material, bool stroke) {
            if (paint.mode == "solid") return sk_sp<SkShader>{};
            if (paint.mode == "image") {
                image = images.fill(paint, scale);
                return sk_sp<SkShader>{};
            }
            if (paint.gradientSpace == "glyph") return sk_sp<SkShader>{};
            if (isMaterialMode(paint.mode)) {
                material = ::subtitle::skia::surfaceMaterial(paint, roleInk, scene.materialPixelScale);
                return sk_sp<SkShader>{};
            }
            return ::subtitle::skia::lineGradient(paint, roleInk, bounds.outlinePad, canvasBounds);
        };
        prepared.gradients = {prepare(look.beforeFillPaint, prepared.images.body[0], prepared.materials.body[0], false),
                              prepare(look.afterFillPaint, prepared.images.body[1], prepared.materials.body[1], false)};
        if (outline)
            prepared.outlineGradients = {prepare(look.beforeStrokePaint, prepared.images.outline[0],
                                                 prepared.materials.outline[0], true),
                                         prepare(look.afterStrokePaint, prepared.images.outline[1],
                                                 prepared.materials.outline[1], true)};
        if (outer)
            prepared.outerGradients = {prepare(look.beforeStroke2Paint, prepared.images.outer[0],
                                               prepared.materials.outer[0], true),
                                       prepare(look.afterStroke2Paint, prepared.images.outer[1],
                                               prepared.materials.outer[1], true)};
        prepareScanline(prepared, look, roleInk, bounds.outlinePad, false);
        if (hasGlyphSpace) {
            glyphBasePaints.emplace(role, std::move(prepared));
        } else {
            domain.paintIndex = int(line.roleBodyPaints.size());
            line.roleBodyPaints.push_back(std::move(prepared));
        }
    }
    for (std::size_t index = 0; index < line.cells.size(); ++index) {
        if (line.cells[index].path.isEmpty()) continue;
        const int role = source.chars[index].styleIndex;
        if (auto it = glyphBasePaints.find(role); it != glyphBasePaints.end()) {
            const auto& look = role < 0 ? base : styles[role];
            const SkRect cellInk = line.cells[index].path.computeTightBounds();
            const float pad = ::subtitle::skia::outlineVisualPad(look.strokeWidth, look.stroke2Width, scale);
            auto cellPaint = it->second;
            const auto overrideGlyph = [&](const PaintStyle& paint, sk_sp<SkShader>& target,
                                         ::subtitle::skia::MaterialPaint& material, bool& glyph) {
                if (cellInk.isEmpty()) return;
                if (isGlyphGradient(paint))
                    target = ::subtitle::skia::lineGradient(paint, cellInk, pad, canvasBounds);
                else if (isGlyphMaterial(paint))
                    material = ::subtitle::skia::surfaceMaterial(paint, cellInk, scene.materialPixelScale);
                else
                    return;
                glyph = true;
            };
            auto& glyph = cellPaint.glyphSpace;
            overrideGlyph(look.beforeFillPaint, cellPaint.gradients[0], cellPaint.materials.body[0], glyph[2][0]);
            overrideGlyph(look.afterFillPaint, cellPaint.gradients[1], cellPaint.materials.body[1], glyph[2][1]);
            if (look.strokeWidth > 0) {
                overrideGlyph(look.beforeStrokePaint, cellPaint.outlineGradients[0], cellPaint.materials.outline[0],
                              glyph[1][0]);
                overrideGlyph(look.afterStrokePaint, cellPaint.outlineGradients[1], cellPaint.materials.outline[1],
                              glyph[1][1]);
            }
            if (look.stroke2Width > 0) {
                overrideGlyph(look.beforeStroke2Paint, cellPaint.outerGradients[0], cellPaint.materials.outer[0],
                              glyph[0][0]);
                overrideGlyph(look.afterStroke2Paint, cellPaint.outerGradients[1], cellPaint.materials.outer[1],
                              glyph[0][1]);
            }
            prepareScanline(cellPaint, look, cellInk, pad, true);
            line.cells[index].bodyPaintIndex = int(line.roleBodyPaints.size());
            line.roleBodyPaints.push_back(std::move(cellPaint));
        } else {
            line.cells[index].bodyPaintIndex = bounds.roles.at(role).paintIndex;
        }
    }
}

bool usesImageGlow(const TextStyle& style) {
    const auto glow = skiaStaticGlow(style);
    return (glow.before.radius > 0 && style.beforeGlowPaint.mode == "image")
        || (glow.after.radius > 0 && style.afterGlowPaint.mode == "image");
}

void resolveRoleGlows(::subtitle::skia::ResolvedLine& line, const TextLine& source, const TextStyle& base,
                      std::span<const TextStyle> styles, const RolePaintBounds* gradientBounds, bool bitmapGradients,
                      SkiaImageFillCache& images, float layoutScale, const SkRect& canvasBounds) {
    auto horizontalBitmapSpan = SkRect::MakeEmpty();
    if (bitmapGradients)
        for (const auto& cell : line.cells)
            if (cell.bitmap) horizontalBitmapSpan.join(cell.bitmap->box);
    std::map<int, int> groups;
    // The existing GPU composites phase layers in first-use role order.
    for (std::size_t index = 0; index < line.cells.size(); ++index) {
        const int role = source.chars[index].styleIndex;
        const auto& style = role < 0 ? base : styles[role];
        auto [it, inserted] = groups.try_emplace(role, -1);
        if (inserted) {
            const auto glow = skiaStaticGlow(style);
            if (glow.before.radius > 0 || glow.after.radius > 0) {
                ::subtitle::skia::GlowGradients gradients;
                const bool hasTextBounds = gradientBounds && !gradientBounds->line.isEmpty();
                const bool hasBitmapFallback = !hasTextBounds && bitmapGradients && !horizontalBitmapSpan.isEmpty();
                if (hasTextBounds || hasBitmapFallback) {
                    const auto shader = [&](const PaintStyle& paint) {
                        if (paint.gradientSpace == "glyph") return sk_sp<SkShader>{};
                        auto ink = hasTextBounds ? gradientBounds->forBodyPaint(role) : horizontalBitmapSpan;
                        if (hasTextBounds && role < 0 && paint.mode == "gradient_horizontal" && !horizontalBitmapSpan.isEmpty()) {
                            ink.fLeft = std::min(ink.fLeft, horizontalBitmapSpan.left());
                            ink.fRight = std::max(ink.fRight, horizontalBitmapSpan.right());
                        }
                        return ::subtitle::skia::lineGradient(paint, ink, hasTextBounds ? gradientBounds->outlinePad : 0.f,
                                                              canvasBounds);
                    };
                    if (glow.before.radius > 0) gradients[0] = shader(style.beforeGlowPaint);
                    if (glow.after.radius > 0) gradients[1] = shader(style.afterGlowPaint);
                }
                ::subtitle::skia::GlowImages glowImages;
                if (glow.before.radius > 0 && style.beforeGlowPaint.mode == "image")
                    glowImages[0] = images.fill(style.beforeGlowPaint, layoutScale);
                if (glow.after.radius > 0 && style.afterGlowPaint.mode == "image")
                    glowImages[1] = images.fill(style.afterGlowPaint, layoutScale);
                it->second = int(line.roleGlows.size());
                line.roleGlows.push_back({glow, {}, std::move(gradients), std::move(glowImages)});
            }
        }
        if (it->second < 0) continue;
        auto& group = line.roleGlows[it->second];
        auto& cell = line.cells[index];
        if (cell.path.isEmpty() && !(bitmapGradients && cell.bitmap && cell.bitmap->decorate)) continue;
        auto gradients = group.gradients;
        const auto glyphPhase = [&](const PaintStyle& paint, bool after) {
            return (after ? group.glow.after : group.glow.before).radius > 0
                && isGradientMode(paint.mode) && paint.gradientSpace == "glyph";
        };
        cell.glyphGlow = {glyphPhase(style.beforeGlowPaint, false), glyphPhase(style.afterGlowPaint, true)};
        if (cell.glyphGlow[0] || cell.glyphGlow[1]) {
            const auto ink = cell.bitmap ? cell.bitmap->box : cell.path.computeTightBounds();
            const auto pad = ::subtitle::skia::outlineVisualPad(style.strokeWidth, style.stroke2Width, layoutScale);
            if (cell.glyphGlow[0])
                gradients[0] = ::subtitle::skia::lineGradient(style.beforeGlowPaint, ink, pad, canvasBounds);
            if (cell.glyphGlow[1])
                gradients[1] = ::subtitle::skia::lineGradient(style.afterGlowPaint, ink, pad, canvasBounds);
        }
        if (cell.bitmap) {
            cell.bitmap->glowGradients = std::move(gradients);
        } else {
            cell.glowGradients = std::move(gradients);
            group.cells.push_back(index);
        }
    }
}

void resolveRoleShadows(::subtitle::skia::ResolvedLine& line, const TextLine& source, const TextStyle& base,
                        const RenderScene& scene, const RolePaintBounds* bounds, SkiaImageFillCache& images,
                        const SkRect& canvasBounds) {
    const auto& styles = scene.charStyles;
    const float layoutScale = scene.layoutReferenceScale;
    std::map<int, ::subtitle::skia::StaticShadow> roles;
    line.cellShadows.reserve(source.chars.size());
    for (std::size_t index = 0; index < source.chars.size(); ++index) {
        const auto& cell = source.chars[index];
        const int role = cell.styleIndex;
        auto [entry, inserted] = roles.try_emplace(role);
        auto& shadow = entry->second;
        const auto& look = role < 0 ? base : styles[role];
        if (inserted && role < 0) {
            shadow = line.shadow;
        } else if (inserted) {
            shadow = skiaStaticShadow(look);
            if (bounds) {
                const auto prepare = [&](auto& state, const PaintStyle& paint) {
                    if (!state.enabled || paint.mode == "solid") return;
                    if (paint.mode == "image") {
                        state.image = images.fill(paint, layoutScale);
                        state.color = SkColorSetARGB(paint.color.alpha, paint.color.red, paint.color.green, paint.color.blue);
                    } else if (isMaterialMode(paint.mode)) {
                        state.material = ::subtitle::skia::surfaceMaterial(paint, bounds->forBodyPaint(role), scene.materialPixelScale);
                    } else if (hasVisibleGradientStops(paint)) {
                        const auto& ink = bounds->forBodyPaint(role);
                        if (!ink.isEmpty())
                            state.shader = ::subtitle::skia::lineGradient(paint, ink, bounds->outlinePad, canvasBounds);
                    }
                };
                prepare(shadow.before, look.beforeDecorPaint);
                prepare(shadow.after, look.afterDecorPaint);
            }
        }
        auto cellShadow = shadow;
        if (auto& guide = line.cells[index].bitmap; guide && guide->decorate && role >= 0) {
            const auto prepareGuide = [&](bool after, const PaintStyle& paint, const PaintStyle& basePaint) {
                if (!isMaterialMode(paint.mode) && !isMaterialMode(basePaint.mode)) return;
                auto& state = guide->shadow[after];
                state = after ? shadow.after : shadow.before;
                if (state.enabled && isMaterialMode(paint.mode) && (!state.material || paint.gradientSpace == "glyph"))
                    state.material = ::subtitle::skia::surfaceMaterial(paint, guide->box, scene.materialPixelScale);
            };
            prepareGuide(false, look.beforeDecorPaint, base.beforeDecorPaint);
            prepareGuide(true, look.afterDecorPaint, base.afterDecorPaint);
        }
        if (bounds && !line.cells[index].path.isEmpty()) {
            const SkRect cellInk = line.cells[index].path.computeTightBounds();
            if (!cellInk.isEmpty()) {
                const float pad = ::subtitle::skia::outlineVisualPad(look.strokeWidth, look.stroke2Width, layoutScale);
                const auto overrideGlyph = [&](auto& state, const PaintStyle& paint) {
                    if (!state.enabled || paint.gradientSpace != "glyph") return;
                    if (isMaterialMode(paint.mode)) {
                        state.material = ::subtitle::skia::surfaceMaterial(paint, cellInk, scene.materialPixelScale);
                        state.glyphShader = true;
                    } else if (hasVisibleGradientStops(paint)) {
                        state.shader = ::subtitle::skia::lineGradient(paint, cellInk, pad, canvasBounds);
                        state.glyphShader = true;
                    }
                };
                overrideGlyph(cellShadow.before, look.beforeDecorPaint);
                overrideGlyph(cellShadow.after, look.afterDecorPaint);
            }
        }
        line.cellShadows.push_back(std::move(cellShadow));
    }
    if (std::ranges::none_of(line.cellShadows, &::subtitle::skia::StaticShadow::visible)) {
        // No cell casts a shadow: the line's own shadow must not come back as a fallback.
        line.cellShadows.clear();
        line.shadow.before.enabled = line.shadow.after.enabled = false;
    }
}
}
