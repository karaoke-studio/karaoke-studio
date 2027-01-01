#include "core/prepared_scene.h"
#include "role_motion.h"
#include "role_ornaments.h"
#include "wipe_front.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkData.h"
#include "include/core/SkFont.h"
#include "include/core/SkFontMetrics.h"
#include "include/core/SkFontMgr.h"
#include "include/core/SkMatrix.h"
#include "include/core/SkTypeface.h"
#include "include/core/SkSurface.h"
#include "include/ports/SkFontMgr_empty.h"
#include <algorithm>
#include <cmath>
#include <map>
#include <stdexcept>

namespace subtitle::skia {
namespace {
template<class Cell>
std::optional<std::array<float, 2>> glowOutlines(const Cell& cell) {
    if (!hasPhaseOutlines(cell)) return {};
    const auto width = [&](bool sung) {
        auto* outline = silhouetteOutline(cell, sung);
        return outline ? outline->phaseWidth(sung) : 0.f;
    };
    return std::array{width(false), width(true)};
}

void includeGlyphInk(SkRect& bounds, const ResolvedCell& cell) {
    if (cell.bitmap) bounds.join(cell.bitmap->box);
    else bounds.join(cell.path.computeTightBounds());
    for (const auto* layer : {&cell.outline, &cell.outerOutline})
        if (*layer) bounds.join((*layer)->path.computeTightBounds().makeOutset((*layer)->blurPad, (*layer)->blurPad));
}

void placeAboveText(SingParticleBurst& item, float edge, bool vertical) {
    const auto& burst = item.burst;
    const auto& kind = burst.kind;
    float& across = vertical ? item.boxW : item.boxH;
    float& origin = vertical ? item.originX : item.originY;
    if (kind == "moon_jump") {
        origin = edge; // Its trajectory already includes the launch gap.
    } else if (burst.singEnergyLayer >= 0) {
        // All components of a flame or bolt share a root, even the tiny sparks.
        origin = edge - across * (vertical ? .38f : .19f);
    } else if (kind == "twinkle" || kind == "twinkle_classic" || kind == "petal"
               || kind == "feather" || kind == "snow" || kind == "snow_solid") {
        // These emit throughout a box and some fall through it. Give them a
        // shorter box entirely above the reading, retaining the full cell width.
        across *= .48f;
        origin = edge - .65f * across - .58f * burst.sizePx;
    } else {
        // Notes and hearts already rise from above the centre of their box.
        const bool lifted = kind == "note" || kind == "heart";
        origin = edge - std::max(.64f * burst.sizePx - (lifted ? .24f * across : 0.f), 0.f);
    }
}

void includeCellPaint(SkRect& bounds, const ResolvedCell& cell) {
    bounds.join(cell.path.getBounds());
    if (const auto& bitmap = cell.bitmap) {
        bounds.join(bitmap->box);
        if (bitmap->decorate) {
            const int radius = std::max(bitmap->glow.before.radius, bitmap->glow.after.radius);
            if (radius > 0) {
                const float pad = std::ceil(radius * 3.5f) + 2.f;
                bounds.join(bitmap->box.makeOutset(pad, pad));
            }
            for (const auto& state : bitmap->shadow)
                if (state.visible()) bounds.join(bitmap->box.makeOffset(state.x, state.y));
        }
    }
    for (const auto* layer : {&cell.outline, &cell.outerOutline})
        if (*layer) bounds.join((*layer)->path.getBounds().makeOutset((*layer)->blurPad, (*layer)->blurPad));
}
void includeShadowPaint(SkRect& bounds, const StaticShadow& shadow) {
    if (bounds.isEmpty()) return;
    const auto silhouette = bounds;
    for (const auto& state : {shadow.before, shadow.after})
        if (state.visible()) {
            const float pad = state.blur + state.spread;
            bounds.join(silhouette.makeOutset(pad, pad).makeOffset(state.x, state.y));
        }
}
}

PreparedScene::PreparedScene(const ResolvedSubtitleInput& input)
    : width_(input.width), height_(input.height), viewport_(input.viewport),
      lineBand_(input.lineBand), visualizer_(input.visualizer) {
    if (width_ < 1 || height_ < 1 || width_ > 8192 || height_ > 8192)
        throw std::runtime_error("Skia: invalid resolved canvas size");
    if (!viewport_.isFinite())
        throw std::runtime_error("Skia 字幕视口变换无效");
    std::size_t totalPoints = 0, totalCells = 0, totalGroups = 0;
    auto bitmapHaloCache = std::make_shared<BitmapHaloCache>(std::size_t(256) << 20);
    for (const auto& source : input.lines) {
        // Keep original row indices in the resolved input for incremental updates.
        // Only omit the drawable line, including its band, signals and particle tails.
        if (source.hidden) continue;
        if (source.endMs < source.startMs) throw std::runtime_error("Skia: invalid resolved line time");
        Line line{{}, source.startMs, source.endMs};
        line.titleWindows = source.titleWindows;
        line.title = source.title;
        line.titlePlacement = source.titlePlacement;
        line.roleBodyPaints = source.roleBodyPaints;
        if (!source.roleEffects.empty() && source.roleEffects.size() != source.cells.size())
            throw std::runtime_error("Skia 角色动效单元数量无效");
        line.roleEffects = source.roleEffects;
        line.noWipe = source.noWipe;
        line.wipeRightToLeft = source.wipeRightToLeft;
        line.vertical = source.vertical;
        line.animation = source.animation;
        // Split a phase only when a cell or a separately coloured volume group owns it.
        const auto overrides = [&](auto phase) {
            const auto owns = [phase](const auto& fx) { return (fx.*phase).effect != "inherit"; };
            return (source.volumeSignal && source.volumeSignal->motion && owns(source.volumeSignal->motion->effect))
                || std::ranges::any_of(line.roleEffects, owns);
        };
        const auto& anim = line.animation;
        line.splitEntry = (anim.inMs > 0 || anim.puddingInMs > 0) && overrides(&RoleEffect::entry);
        line.splitExit = (anim.outMs > 0 || anim.puddingOutMs > 0) && overrides(&RoleEffect::exit);
        line.lineBand = source.lineBand;
        lineBand_.validateEffectBounds(line.lineBand);
        line.lineBandTransition = source.lineBandTransition;
        auto& bandMotion = line.lineBandTransition.character;
        if (bandMotion.entryMs || bandMotion.exitMs) {
            int first = line.endMs, last = line.startMs;
            for (const auto& cell : source.cells) {
                first = std::min(first, wipeStart(cell));
                last = std::max(last, wipeEnd(cell));
            }
            bandMotion.clip(first - line.startMs, line.endMs - last);
        }
        line.beforeGradient = source.beforeGradient;
        line.afterGradient = source.afterGradient;
        line.beforeOutlineGradient = source.beforeOutlineGradient;
        line.afterOutlineGradient = source.afterOutlineGradient;
        line.beforeOuterGradient = source.beforeOuterGradient;
        line.afterOuterGradient = source.afterOuterGradient;
        line.images = source.images;
        line.materials = source.materials;
        line.shadow = source.shadow;
        if (!source.cellShadows.empty() && source.cellShadows.size() != source.cells.size())
            throw std::runtime_error("Skia 角色阴影单元数量无效");
        line.cellShadows = source.cellShadows;
        line.glow = PreparedGlow::prepare(source.glow);
        if (!line.glow.empty()) line.particleEntryGlow = source.particleEntryGlow;
        const bool rubyUtopiaEntry = source.utopiaTransition.enter && !source.rubyGroups.empty();
        if (line.particleEntryGlow != ParticleEntryGlow::None || rubyUtopiaEntry)
            for (auto& layer : line.glow) layer.prepareBytePasses();
        line.bodyGlowTransitionBounds = source.bodyGlowTransitionBounds;
        line.isolateVerticalDecoration = line.vertical && (line.shadow.visible() || !line.glow.empty()
            || std::ranges::any_of(source.rubyGroups, [](const auto& group) { return group.shadow.visible() || group.glow; }));
        line.noise = source.noise;
        line.visualEntry = source.visualEntry;
        line.visualEntry.entering = true;
        line.visualExit = source.visualExit;
        line.scramble = source.scramble;
        line.characterFade = source.characterFade;
        const bool visualTransition = line.visualEntry.kind != VisualExitKind::None || line.visualExit.kind != VisualExitKind::None;
        const bool needsTransitionInk = line.visualEntry.usesGlyphBounds() || line.visualExit.usesGlyphBounds();
        const bool includeDecorations = line.isolateVerticalDecoration || line.animation.active()
            || visualTransition || source.postFilters.active();
        const bool needsPaintBounds = includeDecorations || line.characterFade.active() || !line.titleWindows.empty();
        line.characterGeometry = source.characterGeometry;
        line.rubyGeometryComposition = source.rubyGeometryComposition;
        line.geometryOwnsPose = source.geometryOwnsPose || source.rubyGeometryComposition;
        line.singingScale = source.singingScale;
        line.rubySingingOrigin = source.rubySingingOrigin;
        line.utopiaTransition = source.utopiaTransition;
        const auto glowPeak = [&](const CharacterPivot& pivot) {
            return rubyUtopiaEntry ? UtopiaTransition::entryScaleMatrix(pivot, UtopiaTransition::entryPeakScale)
                                   : line.singingScale.peakMatrix(pivot);
        };
        line.transformedWipe = source.transformedWipe;
        line.wipeFeather = std::isfinite(source.wipeFeather) ? std::max(source.wipeFeather, 0.f) : 0.f;
        line.scanline = source.scanline;
        const auto& band = source.scanline;
        if (band.enabled && (!std::isfinite(band.halfWidth) || band.halfWidth < .5f || band.halfWidth > 8192
                             || !std::isfinite(band.solidPad) || band.solidPad < 4 || band.solidPad > 8192
                             || !std::isfinite(band.restingPad) || band.restingPad < .5f || band.restingPad > 8192
                             || !std::isfinite(band.softness) || band.softness < 0 || band.softness > band.halfWidth
                             || !std::isfinite(band.paint.brightness) || band.paint.brightness < 0 || band.paint.brightness > 1
                             || band.vertical != source.vertical || band.rightToLeft != source.wipeRightToLeft
                             || (band.vertical && ((band.shape && !band.shape.guidingStar()) || band.image || source.utopiaTransition.active()
                                 || (band.rightToLeft && !source.rubyGroups.empty())))
                             || source.noWipe || (!band.rubyHighlight && !source.rubyGroups.empty())))
            throw std::runtime_error("Skia 扫字线的方向、画笔或布局组合无效");
        if (source.particles.size() > 4096) throw std::runtime_error("Skia 字幕粒子数量超限");
        for (const auto& item : source.particles) {
            const auto& burst = item.burst;
            const bool verticalStar = (burst.kind == "twinkle" && burst.sweep == 1)
                || (burst.kind == "twinkle_classic" && burst.sweep == 0);
            const bool verticalShape = burst.sweep == 0
                && (burst.kind == "note" || burst.kind == "heart" || burst.kind == "paw_stamp" || burst.kind == "ripple"
                    || burst.kind == "bubble" || burst.kind == "sprinkle" || burst.kind == "moon_jump"
                    || burst.kind == "petal" || burst.kind == "feather" || burst.kind == "snow"
                    || burst.kind == "snow_solid" || burst.kind == "lightning" || burst.kind == "lightning_glow");
            const bool verticalFlame = (burst.sweep == 2 && (burst.kind == "flame" || burst.kind == "flame_alt"))
                || (burst.sweep == 0 && (burst.kind == "flame_glow" || burst.kind == "smoke"
                    || burst.kind == "ember" || burst.kind == "spark"));
            const bool verticalSinging = source.vertical && (verticalStar || verticalShape || verticalFlame);
            const bool verticalScanline = source.vertical && band.enabled && burst.kind == "scanline" && burst.sweep == 0;
            const bool scanline = burst.kind == "scanline";
            if (!item.sprite.isFinite() || !std::isfinite(item.originX) || !std::isfinite(item.originY)
                || !std::isfinite(item.boxW) || !std::isfinite(item.boxH) || item.boxW < 1 || item.boxH < 0
                || (source.vertical && !verticalSinging && !verticalScanline)
                || (scanline && !band.enabled && !source.noWipe) || burst.reverse != (source.wipeRightToLeft && scanline))
                throw std::runtime_error("Skia 字幕粒子未支持此布局或方向");
        }
        const auto underlay = [](const auto& item) { return item.burst.aboveText; };
        const auto count = std::ranges::count_if(source.particles, underlay);
        line.underlayParticles.reserve(count);
        line.particles.reserve(source.particles.size() - count);
        for (const auto& item : source.particles)
            (underlay(item) ? line.underlayParticles : line.particles).push_back(item);
        line.particleVisibility = source.particleVisibility;
        line.postFilters = source.postFilters;
        line.shapeSignal = source.shapeSignal;
        line.volumeSignal = source.volumeSignal;
        if (source.wipeRightToLeft && std::ranges::any_of(source.rubyGroups, [](const auto& ruby) {
                return !ruby.rightToLeft;
            }))
            throw std::runtime_error("Skia 反向走字行不能携带注音组");
        if (source.translations.size() > 4096) throw std::runtime_error("Skia 页面位移窗口数量超限");
        for (const auto& translation : source.translations) {
            if (!std::isfinite(translation.x) || !std::isfinite(translation.y)
                || translation.endMs <= translation.startMs
                || (!line.translations.empty() && translation.startMs < line.translations.back().endMs))
                throw std::runtime_error("Skia 页面位移窗口无效或重叠");
            line.translations.push_back(translation);
        }
        for (const auto& cell : source.cells) {
            if (++totalCells > 65536) throw std::runtime_error("Skia 字形单元总数超限");
            if (!cell.path.isFinite() || !std::isfinite(cell.left) || !std::isfinite(cell.right)
                || cell.right < cell.left || cell.endMs < cell.startMs
                || !std::isfinite(cell.strokeFlashWidth) || cell.strokeFlashWidth < 0)
                throw std::runtime_error("Skia: invalid resolved glyph geometry/time");
            if (source.vertical && (!std::isfinite(cell.top) || !std::isfinite(cell.bottom) || cell.bottom <= cell.top))
                throw std::runtime_error("Skia 竖排单元框无效");
            if (cell.adjustedWipeEnd && cell.wipePoints.empty())
                throw std::runtime_error("Skia 重叠走字缺少基本时钟");
            if (!cell.wipePoints.empty()) {
                if (cell.wipePoints.size() < 2 || cell.wipePoints.size() > 4096
                    || (totalPoints += cell.wipePoints.size()) > 1048576
                    || cell.wipePoints.front().position != 0
                    || (!cell.adjustedWipeEnd && cell.wipePoints.back().position != 1))
                    throw std::runtime_error("Skia 分段走字端点或数量无效");
                int previousTime = -172800000;
                float previousPosition = 0;
                for (const auto& point : cell.wipePoints) {
                    const bool terminal = cell.adjustedWipeEnd && &point == &cell.wipePoints.back();
                    if (point.timeMs < previousTime || point.timeMs > 172800000
                        || !std::isfinite(point.position) || point.position < 0
                        || (!terminal && point.position < previousPosition) || point.position > 1)
                        throw std::runtime_error("Skia 分段走字包含无效、反向或非有限数据");
                    previousTime = point.timeMs;
                    previousPosition = point.position;
                }
            }
            if (cell.bitmap && (!cell.path.isEmpty() || cell.outline || cell.outerOutline
                                || cell.strokeFlashWidth > 0))
                throw std::runtime_error("Skia 图片导唱符走字单元的布局无效");
            if (cell.bodyPaintIndex < -1 || cell.bodyPaintIndex >= int(line.roleBodyPaints.size()))
                throw std::runtime_error("Skia 正文角色画笔索引无效");
            if (cell.outline) line.hasOutline = true;
            if (cell.outerOutline) line.hasOuterOutline = true;
            if (cell.strokeFlashWidth > 0) line.hasStrokeFlash = true;
            if (needsPaintBounds) includeCellPaint(line.paintBounds, cell);
            if (needsTransitionInk) includeGlyphInk(line.transitionInk, cell);
            for (auto& glow : line.glow)
                glow.appendCell(cell.path, glowPeak(cell.pivot), {}, {}, {}, glowOutlines(cell));
            line.cells.push_back({cell.path, cell.left, cell.right, cell.startMs, cell.endMs,
                                  cell.before, cell.after, cell.wipePoints, cell.adjustedWipeEnd,
                                  cell.top, cell.bottom, cell.outline, cell.outerOutline, cell.pivot, cell.strokeFlashWidth,
                                  cell.bitmap ? std::make_shared<const PreparedBitmapGuide>(*cell.bitmap, bitmapHaloCache)
                                              : nullptr, cell.bodyPaintIndex, cell.strokeFlashStrength, cell.strokeFlashColor,
                                  cell.roleNoWipe, cell.roleFeather.value_or(source.wipeFeather)});
            line.wipeFeather = std::max(line.wipeFeather, line.cells.back().wipeFeather);
        }
        line.bandReflection = lineBand_.prepareReflection(source.cells, line.lineBand);
        for (const auto& group : source.roleGlows) {
            auto layers = PreparedGlow::prepare(group.glow);
            for (auto index : group.cells) {
                if (index >= line.cells.size()) throw std::runtime_error("Skia 角色光晕单元索引无效");
                const auto& cell = line.cells[index];
                const auto peak = line.singingScale.peakMatrix(cell.pivot);
                for (auto& layer : layers)
                    layer.appendCell(cell.path, peak, source.cells[index].glowGradients, group.images,
                                     source.cells[index].glyphGlow, glowOutlines(cell));
            }
            line.roleGlows.push_back({std::move(layers), group.cells});
        }
        const bool roleUtopiaExit = std::ranges::any_of(line.roleEffects, [](const RoleEffect& role) {
            return role.exit.effect == "utopia" && role.exit.durationMs > 0;
        });
        if (line.utopiaTransition.leave || roleUtopiaExit) {
            line.followingDone.resize(line.cells.size());
            const Cell* next = nullptr;
            for (std::size_t cursor = line.cells.size(); cursor > 0; --cursor) {
                const auto& cell = line.cells[cursor - 1];
                const int duration = roleUtopiaExit && line.roleEffects[cursor - 1].exit.effect == "utopia"
                    ? line.roleEffects[cursor - 1].exit.durationMs : 750;
                line.followingDone[cursor - 1] = next ? std::max(next->endMs, cell.endMs)
                    : cell.endMs + std::max(line.utopiaTransition.tailMs - duration, 0);
                if (!cell.path.isEmpty() || cell.bitmap) next = &cell;
            }
            for (const auto& group : source.rubyGroups) {
                const auto span = roleUtopiaExit && !group.utopiaExitSpan ? group.roleSpan : group.utopiaExitSpan;
                if (!span) continue;
                const auto [first, last] = *span;
                if (last >= line.followingDone.size() || last <= first) continue;
                for (auto index = first; index < last; ++index) line.followingDone[index] = line.followingDone[last];
            }
        }
        if (includeDecorations) {
            const auto bodyBounds = line.paintBounds;
            includeShadowPaint(line.paintBounds, line.shadow);
            for (const auto& shadow : line.cellShadows) {
                auto bounds = bodyBounds;
                includeShadowPaint(bounds, shadow);
                line.paintBounds.join(bounds);
            }
        }
        struct RubyGlowEntry {
            std::size_t index = 0, nextCell = 0;
            std::optional<StaticGlow> parameters;
        };
        std::map<std::pair<bool, int>, RubyGlowEntry> rubyGlowEntries;
        for (const auto& group : source.rubyGroups) {
            line.hasRubyShadow |= group.shadow.visible();
            if (group.fadeOwner && *group.fadeOwner >= line.cells.size())
                throw std::runtime_error("Skia 注音逐字淡化索引超限");
            totalCells += group.cells.size();
            if (++totalGroups > 4096 || totalCells > 65536) throw std::runtime_error("Skia 注音组或单元总数超限");
            std::optional<std::size_t> glowOffset;
            if (group.glow) {
                auto& lane = line.rubyGlows[group.lower];
                auto& entry = rubyGlowEntries[{group.lower, group.glowStyle}];
                // 横排仅在同一角色的前后态光晕及描边宽度均相同时合批；渐变和纹理仍按字形绑定。
                if (!entry.parameters || (!source.vertical && *entry.parameters != *group.glow)) {
                    entry = {lane.size(), 0, group.glow};
                    lane.push_back({PreparedGlow::prepare(*group.glow), {}});
                    if (rubyUtopiaEntry)
                        for (auto& phase : lane.back().phases) phase.prepareBytePasses();
                }
                auto& preparedGlow = lane[entry.index];
                glowOffset = entry.nextCell;
                entry.nextCell += group.cells.size();
                preparedGlow.readings.push_back(line.rubyGroups.size());
                for (auto& layer : preparedGlow.phases)
                    for (const auto& cell : group.cells)
                        layer.appendCell(cell.path, line.singingScale.puddingStrength > 0.f && !rubyUtopiaEntry
                            ? SkMatrix::I() : glowPeak(cell.pivot), cell.glowGradients, group.glowImages, cell.glyphGlow,
                            glowOutlines(cell));
            }
            if (group.utopiaExitOwner && (!line.utopiaTransition.leave || *group.utopiaExitOwner >= line.followingDone.size()))
                throw std::runtime_error("Skia 上注音 Utopia 退场归属无效");
            if (group.puddingSpan && group.puddingSpan->second >= line.cells.size())
                throw std::runtime_error("Skia 布丁弹字注音归属无效");
            line.rubyGroups.emplace_back(group, source.noWipe, source.vertical, glowOffset);
            if (needsPaintBounds) {
                SkRect groupBounds = SkRect::MakeEmpty();
                for (const auto& cell : group.cells) {
                    includeCellPaint(groupBounds, cell);
                    if (needsTransitionInk) includeGlyphInk(line.transitionInk, cell);
                }
                if (includeDecorations)
                    includeShadowPaint(groupBounds, group.shadow);
                line.paintBounds.join(groupBounds);
            }
        }
        if (line.characterFade.active() || includeDecorations) {
            for (const auto& layer : line.glow) line.paintBounds.join(layer.sourceBounds());
            for (const auto& group : line.roleGlows)
                for (const auto& layer : group.phases) line.paintBounds.join(layer.sourceBounds());
            for (const auto& lane : line.rubyGlows)
                for (const auto& group : lane)
                    for (const auto& layer : group.phases) line.paintBounds.join(layer.sourceBounds());
        }
        if (!line.paintBounds.isEmpty()) line.paintBounds.outset(1.f, 1.f);
        if (line.visualEntry.usesBurstSeeds() || line.visualExit.usesBurstSeeds()) {
            const auto& burst = line.visualEntry.usesBurstSeeds() ? line.visualEntry : line.visualExit;
            line.burstSeeds = VisualExit::prepareBurstSeeds(source, line.transitionInk, burst.fontPx);
        }
        if (line.visualEntry.usesCellBounds() || line.visualExit.usesCellBounds()) {
            for (const auto& cell : source.cells) {
                const auto box = cell.bitmap ? cell.bitmap->box : cell.path.getBounds();
                if (!box.isEmpty())
                    line.transitionCells.push_back(box.makeOffset(-line.paintBounds.left(), -line.paintBounds.top()));
            }
            std::ranges::sort(line.transitionCells, {}, [&](const SkRect& box) {
                if (line.vertical) return box.centerY();
                return line.wipeRightToLeft ? -box.centerX() : box.centerX();
            });
        }
        if (std::ranges::any_of(source.cells, [](const auto& cell) {
                return cell.bitmap && cell.bitmap->decorate;
            })) {
            for (const auto& cell : line.cells) {
                if (cell.bitmap) line.bitmapClipInk.join(cell.bitmap->box());
                else if (!cell.path.isEmpty()) line.bitmapClipInk.join(cell.path.computeTightBounds());
            }
        }
        if (std::ranges::any_of(line.cells, [](const auto& cell) {
                return cell.bitmap && cell.bitmap->wipes() && cell.bitmap->usesLineFront();
            })) {
            SkRect ink = SkRect::MakeEmpty();
            for (const auto& cell : line.cells) {
                if (cell.bitmap) ink.join(cell.bitmap->box());
                else if (!cell.path.isEmpty()) ink.join(cell.path.computeTightBounds());
            }
            const float start = line.vertical ? ink.top() : ink.left();
            const float end = line.vertical ? ink.bottom() : ink.right();
            line.bitmapLineFrontOrigin = line.wipeRightToLeft ? end : start;
        }
        line.scanline.prepareRuns(line.cells);
        const bool radialBlur = std::ranges::any_of(line.postFilters.filters, [](const auto& filter) {
            return filter.kind == PostFilterKind::RadialBlur && filter.active();
        });
        if (radialBlur || line.animation.hasPudding() || line.scanline.enabled || line.characterGeometry.active()
            || line.shadow.visible() || !line.cellShadows.empty()) {
            SkRect ink = SkRect::MakeEmpty();
            for (const auto& cell : line.cells)
                if (!cell.path.isEmpty()) ink.join(cell.path.computeTightBounds());
            if (!ink.isEmpty()) {
                if (line.scanline.vertical)
                    line.inkStart = line.scanline.rightToLeft ? ink.bottom() : ink.top();
                else
                    line.inkStart = line.scanline.rightToLeft ? ink.right() : ink.left();
            }
            line.inkTop = ink.isEmpty() ? 0.f : ink.fTop;
            // The GPU's motion centre spans the line's fill box, bitmap guides included.
            SkRect motionInk = ink;
            for (const auto& cell : line.cells)
                if (cell.bitmap) motionInk.join(cell.bitmap->box());
            if (!motionInk.isEmpty()) line.characterMotionCenter = motionInk.centerX();
            if (line.animation.hasPudding()) line.puddingInk = motionInk;
            if (line.shadow.visible() || !line.cellShadows.empty()) line.decorationInk = ink;
            line.bodyInk = radialBlur && ink.isEmpty() ? motionInk : ink;
        }
        if (line.volumeSignal && line.characterGeometry.exit == "converge_out") {
            const auto& signal = *line.volumeSignal;
            // The convergence target includes the complete column group and the lyric layout.
            const float left = std::min(signal.groupLeft, signal.textOriginX);
            float right = std::max(signal.groupRight, signal.textOriginX + 1.f);
            for (const auto& cell : line.cells) right = std::max(right, cell.pivot.layoutRight);
            line.characterMotionCenter = (left + right) * .5f;
        }
        line.hasRaisedDrops = std::ranges::any_of(line.roleEffects, [](const auto& fx) { return fx.drip.aboveText; });
        const bool hasUnderlay = !line.underlayParticles.empty() || line.hasRaisedDrops;
        if (line.scanline.shape.guidingStar() || source.characterMotion.usesStar() || hasUnderlay) {
            // The star travels below the bottom reading or to the left of a vertical column.
            SkRect bounds = SkRect::MakeEmpty();
            for (const auto& cell : source.cells) includeGlyphInk(bounds, cell);
            for (const auto& group : source.rubyGroups)
                for (const auto& cell : group.cells) includeGlyphInk(bounds, cell);
            line.starEdge = line.vertical ? bounds.left() : bounds.bottom();
            // A shared edge also protects taller neighbours and spanning readings.
            line.particleEdge = line.vertical ? bounds.left() : bounds.top();
            for (auto& item : line.underlayParticles) placeAboveText(item, line.particleEdge, line.vertical);
            if (hasUnderlay) underlayLines_.push_back(lines_.size());
        }
        if (source.characterMotion.active())
            line.characterMotion.emplace(source, line.starEdge);
        if (line.scanline.shape && !line.scanline.shape.guidingStar())
            for (const auto& group : source.rubyGroups)
                for (const auto& cell : group.cells)
                    if (!cell.path.isEmpty()) {
                        const float top = cell.path.computeTightBounds().fTop;
                        line.rubyInkTop = std::min(line.rubyInkTop.value_or(top), top);
                    }
        lines_.push_back(std::move(line));
    }
}
PreparedScene::PreparedScene(const SubtitleInput& input) : width_(input.width), height_(input.height) {
    if (width_ < 1 || height_ < 1 || width_ > 8192 || height_ > 8192)
        throw std::runtime_error("Skia P04: invalid canvas size");
    auto manager = SkFontMgr_New_Custom_Empty();
    for (const auto& source : input.lines) {
        if (!std::isfinite(source.fontSize) || source.fontSize <= 0 || source.fontSize > 2048
            || !std::isfinite(source.letterSpacing) || !std::isfinite(source.spaceWidth)
            || !std::isfinite(source.centerX) || !std::isfinite(source.bottomY)
            || source.visibleEndMs < source.visibleStartMs)
            throw std::runtime_error("Skia P04: invalid line geometry/time");
        auto face = manager->makeFromData(SkData::MakeWithCopy(source.fontBytes.data(), source.fontBytes.size()));
        if (!face) throw std::runtime_error("Skia P04: cannot decode supplied font snapshot");
        SkFont font(face, source.fontSize);
        font.setHinting(SkFontHinting::kNone);
        font.setEdging(SkFont::Edging::kAntiAlias);
        SkFontMetrics metrics;
        font.getMetrics(&metrics);
        const float baseline = source.bottomY - metrics.fDescent;
        Line line{{}, source.visibleStartMs, source.visibleEndMs};
        float cursor = 0;
        for (const auto& cell : source.cells) {
            if (cell.codepoint < 32 || cell.codepoint > 126 || cell.endMs < cell.startMs)
                throw std::runtime_error("Skia P04: only printable ASCII cells are supported; P05 shaping required");
            auto glyph = font.unicharToGlyph(cell.codepoint);
            if (!glyph) throw std::runtime_error("Skia P04: supplied font misses a required glyph");
            float advance = 0;
            font.getWidths({&glyph, 1}, {&advance, 1});
            if (cell.codepoint == ' ') advance = source.spaceWidth;
            auto path = font.getPath(glyph);
            if (!path && cell.codepoint != ' ')
                throw std::runtime_error("Skia P04: outline unavailable (bitmap/color glyph not supported)");
            line.cells.push_back({path.value_or(SkPath()).makeTransform(SkMatrix::Translate(cursor, baseline)),
                                  cursor, cursor + advance, cell.startMs, cell.endMs, source.beforeArgb, source.afterArgb});
            cursor += advance + source.letterSpacing;
        }
        const float left = source.centerX - (cursor - (source.cells.empty() ? 0 : source.letterSpacing)) / 2;
        for (auto& cell : line.cells) {
            cell.path = cell.path.makeTransform(SkMatrix::Translate(left, 0));
            cell.left += left;
            cell.right += left;
        }
        lines_.push_back(std::move(line));
    }
}

SkPoint PreparedScene::Line::translationAt(int timeMs) const {
    for (const auto& translation : translations)
        if (translation.startMs <= timeMs && timeMs < translation.endMs) return {translation.x, translation.y};
    return {0, 0};
}

void PreparedScene::drawLineBands(SkCanvas& canvas, int timeMs) const {
    if (!lineBand_.image || lineBand_.opacity <= 0) return;
    struct PaintedBand { SkRect bounds; float alpha; };
    std::vector<PaintedBand> painted;
    for (const auto& line : lines_) {
        if (timeMs < line.startMs || timeMs >= line.endMs || line.lineBand.isEmpty()) continue;
        const auto animation = line.animation.at(timeMs, line.startMs, line.endMs);
        const float entryPhase = line.visualEntry.entryProgress(timeMs, line.startMs);
        const float exitPhase = line.visualExit.exitProgress(timeMs, line.endMs);
        const auto* visual = entryPhase > 0.f ? &line.visualEntry
                           : exitPhase > 0.f ? &line.visualExit : nullptr;
        const float visualPhase = std::max(entryPhase, exitPhase);
        if (visualPhase >= 1.f) continue;
        // 电子特效只处理歌词，避免横跨画面的行底图也发生撕裂、卷动或发光。
        const bool fadeBand = visual && visual->fadesLineBand();
        const float alpha = lineBand_.opacity * animation.opacity
            * (line.characterMotion ? line.characterMotion->bandOpacity(timeMs) : 1.f)
            * line.lineBandTransition.opacityAt(timeMs, line.startMs, line.endMs);
        if (alpha <= 0) continue;
        const auto origin = line.translationAt(timeMs);
        const auto layerBounds = line.lineBand.makeOffset(origin.x() + animation.dx, origin.y() + animation.dy);
        auto bounds = layerBounds;
        float sx = 1.f, sy = 1.f, centerX = 0.f, bottom = 0.f;
        if (animation.squash != 0.f && !line.puddingInk.isEmpty()) {
            const auto& ink = line.puddingInk;
            const float limit = .45f * line.animation.puddingEm;
            sx = 1.f + animation.squash * std::min(.075f, limit / std::max(ink.width(), 1.f));
            sy = 1.f - animation.squash * std::min(.18f, limit / std::max(ink.height(), 1.f));
            centerX = ink.centerX() + origin.x() + animation.dx;
            bottom = ink.bottom() + origin.y() + animation.dy;
            bounds = SkRect::MakeLTRB(centerX + (bounds.left() - centerX) * sx,
                                      bottom + (bounds.top() - bottom) * sy,
                                      centerX + (bounds.right() - centerX) * sx,
                                      bottom + (bounds.bottom() - bottom) * sy);
        }
        const float visibleAlpha = alpha * (1.f - visualPhase);
        const auto drawBand = [&](SkCanvas& target) {
            SkAutoCanvasRestore restore(&target, true);
            if (sx != 1.f || sy != 1.f) {
                target.translate(centerX, bottom);
                target.scale(sx, sy);
                target.translate(-centerX, -bottom);
            }
            lineBand_.draw(target, layerBounds, fadeBand ? visibleAlpha : alpha, timeMs, line.bandReflection);
        };
        if (std::ranges::any_of(painted, [&](const auto& other) {
                SkRect overlap;
                if (visibleAlpha > other.alpha + 0.02f || !overlap.intersect(bounds, other.bounds)) return false;
                const float smaller = std::min(bounds.width() * bounds.height(), other.bounds.width() * other.bounds.height());
                return overlap.width() * overlap.height() > 0.55f * smaller;
            })) continue;
        painted.push_back({bounds, visibleAlpha});
        if (!visual || fadeBand) {
            drawBand(canvas);
            continue;
        }
        // The band is a separate background layer, but uses the same whole-line
        // transition phase and compositor as the caption above it.
        const float pad = std::max(128.f, 2.f * visual->fontPx);
        auto region = bounds.makeOutset(pad, pad);
        if (!region.intersect(canvas.getLocalClipBounds().makeOutset(pad, pad))) continue;
        const auto capture = region.roundOut();
        auto scratch = canvas.makeSurface(SkImageInfo::MakeN32Premul(capture.width(), capture.height()));
        if (!scratch) throw std::runtime_error("Skia 行背景转场图层分配失败");
        auto& target = *scratch->getCanvas();
        target.clear(SK_ColorTRANSPARENT);
        target.translate(float(-capture.left()), float(-capture.top()));
        drawBand(target);
        auto image = scratch->makeImageSnapshot();
        if (!image) throw std::runtime_error("Skia 行背景转场快照生成失败");
        SkAutoCanvasRestore restore(&canvas, true);
        canvas.translate(float(capture.left()), float(capture.top()));
        const auto ink = bounds.makeOffset(float(-capture.left()), float(-capture.top()));
        visual->composite(canvas, *image, ink, visualPhase, false, line.wipeRightToLeft,
                          bounds.width() * bounds.height());
    }
}

float PreparedScene::titleOpacity(const Line& line, int tMs, float* crystalProgress) {
    float opacity = 0.f;
    float strongest = 0.f;
    for (const auto& window : line.titleWindows) {
        if (tMs < window.startMs || tMs > window.endMs) continue;
        const float head = window.fadeInMs ? float(tMs - window.startMs) / window.fadeInMs : 1.f;
        const float tail = window.fadeOutMs ? float(window.endMs - tMs) / window.fadeOutMs : 1.f;
        const float coverage = std::min({1.f, head, tail});
        if (coverage <= strongest) continue;
        strongest = coverage;
        opacity = coverage;
        if (crystalProgress) {
            // 沿用透明度择窗；晶片承担所选一端的显隐，另一端的普通淡变仍可同时生效。
            const bool crystalIn = line.visualEntry.kind == VisualExitKind::Crystal;
            const bool crystalOut = line.visualExit.kind == VisualExitKind::Crystal;
            const int elapsed = tMs - window.startMs, remaining = window.endMs - tMs;
            const float inPhase = crystalIn && window.fadeInMs ? float(window.fadeInMs - elapsed) / window.fadeInMs : 0.f;
            const float outPhase = crystalOut && window.fadeOutMs ? float(window.fadeOutMs - remaining) / window.fadeOutMs : 0.f;
            *crystalProgress = std::max({0.f, inPhase, outPhase});
            opacity = std::min({1.f, crystalIn ? 1.f : head, crystalOut ? 1.f : tail});
        }
    }
    return opacity;
}

int PreparedScene::bodyLevel(const Line& line, int tMs) {
    const bool textVisible = line.startMs <= tMs && tMs < line.endMs;
    if (!textVisible && !line.particleVisibility.outside(line.particles, tMs, line.startMs)
        && !line.particleVisibility.outside(line.underlayParticles, tMs, line.startMs)) return 0;
    // 倒放首帧完全透明，使预览与导出共享的空帧判断也符合实际像素。
    if (tMs == line.startMs && line.visualEntry.entryProgress(tMs, line.startMs) >= 1.f) return 0;
    return line.noise.levelAt(tMs, line.startMs, line.endMs);
}

void PreparedScene::releaseGlowCaches(const Line& line) {
    for (const auto& layer : line.glow) layer.releaseCache();
}

// 截取当前行一次，完整保留预乘颜色、描边、上下层注音、走字高亮和叠加的画面滤镜。
void PreparedScene::drawVisualTransition(SkCanvas& canvas, const Line& line, const VisualExit& effect,
                                         int time, float progress, int noiseLevel, float titleAlpha, int mediaTimeMs) const {
    if (progress >= 1.f) return;
    const auto pose = line.animation.at(time, line.startMs, line.endMs);
    const auto placement = line.translationAt(time);
    auto ink = line.paintBounds.makeOffset(pose.dx + placement.x(), pose.dy + placement.y());
    if (ink.isEmpty()) return;
    const float em = std::max(4.f, effect.fontPx);
    // 自定义灯柱、图片和粒子可伸出正文框，这些组合沿用画布级捕获；常规歌词只截字面区域。
    const bool fullLine = !line.roleEffects.empty() || noiseLevel < 64 || line.shapeSignal || line.volumeSignal || !line.particles.empty()
        || line.scanline.shape || line.singingScale.active || line.utopiaTransition.active()
        || line.characterGeometry.inWindow(time, line.startMs, line.endMs)
        || line.characterFade.side(time, line.startMs, line.endMs) != 0;
    const SkRect frame = SkRect::MakeWH(float(width_), float(height_));
    const float reach = (effect.usesBurstSeeds() || effect.usesSwordMotion() ? 4.5f : 2.f) * em;
    const SkRect visible = canvas.getLocalClipBounds().makeOutset(reach, reach);
    // 变换视口下可见的原始文字可能位于标准画布以外；取逆映射后的视口，给飞入的碎片留边。
    SkRect region = fullLine ? (viewport_.isIdentity() || noiseLevel < 64 ? frame : visible) : ink;
    if (!fullLine) {
        // 每个参与链式处理的滤镜都可能把内容推远一段，叠加时边距相加。
        const int chained = std::max(line.postFilters.chainedCount(), line.postFilters.active() ? 1 : 0);
        const float pad = chained ? 128.f * float(chained) * std::max(.25f, line.postFilters.layoutScale()) : 2.f;
        region.outset(pad, pad);
        // 向行中心收缩或绕行中心旋转时，原本在视口外的字也会进入画面，不能提前裁掉。
        const bool contracts = effect.kind == VisualExitKind::BlackHole || effect.kind == VisualExitKind::SpaceFold
            || effect.kind == VisualExitKind::RiftSlash || effect.kind == VisualExitKind::BladeStorm;
        if (!contracts && !region.intersect(visible)) return;
    }
    // 预算跟随原始行/文档分辨率，视口平移或裁剪不会改变随机网格密度。
    const bool needsWideBudget = !line.roleEffects.empty() || line.shapeSignal || line.volumeSignal || !line.particles.empty() || line.scanline.shape
        || line.singingScale.active || line.utopiaTransition.active() || line.characterGeometry.active()
        || line.characterFade.active() || line.noise.entryMs > 0 || line.noise.exitMs > 0;
    const float area = needsWideBudget ? frame.width() * frame.height() : ink.width() * ink.height();
    if ((region.width() > 8192.f || region.height() > 8192.f) && !region.intersect(frame)) return;
    const auto capture = region.roundOut();
    auto scratch = canvas.makeSurface(SkImageInfo::MakeN32Premul(capture.width(), capture.height()));
    if (!scratch) throw std::runtime_error("Skia 视觉动画字幕图层分配失败");
    auto& target = *scratch->getCanvas();
    target.clear(SK_ColorTRANSPARENT);
    target.translate(float(-capture.left()), float(-capture.top()));
    drawLine(target, line, time, true, titleAlpha, mediaTimeMs);
    auto image = scratch->makeImageSnapshot();
    if (!image) throw std::runtime_error("Skia 视觉动画字幕快照生成失败");
    if (noiseLevel < 64) {
        // 极短句两端窗口可能重合，先应用原有噪点遮罩，再绘制本帧的视觉动画。
        target.clear(SK_ColorTRANSPARENT);
        line.noise.composite(target, *image, noiseLevel);
        image = scratch->makeImageSnapshot();
        if (!image) throw std::runtime_error("Skia 视觉动画噪点图层生成失败");
    }
    SkAutoCanvasRestore restore(&canvas, true);
    canvas.translate(float(capture.left()), float(capture.top()));
    // 保留完整的截图和装饰，只让沿字面生成的光使用不含滤镜留白的轮廓。
    if (effect.usesGlyphBounds() && !line.transitionInk.isEmpty())
        ink = line.transitionInk.makeOffset(pose.dx + placement.x(), pose.dy + placement.y());
    ink.offset(float(-capture.left()), float(-capture.top()));
    effect.composite(canvas, *image, ink, progress, line.vertical, line.wipeRightToLeft, area, line.transitionCells,
                     line.burstSeeds);
}

bool PreparedScene::hasContent(int tMs) const {
    // Mirrors draw(): a frame that only receives the transparent clear is
    // empty. Line bands count while any band's line is on screen.
    if (visualizer_ && visualizer_->visibleAt(tMs)) return true;
    if (lineBand_.image && lineBand_.opacity > 0)
        for (const auto& line : lines_)
            if (tMs >= line.startMs && tMs < line.endMs && !line.lineBand.isEmpty()) return true;
    return std::ranges::any_of(lines_, [tMs](const auto& line) {
        return line.titleWindows.empty() ? bodyLevel(line, tMs) != 0 : titleOpacity(line, tMs) > 0.f;
    });
}

void PreparedScene::draw(SkCanvas& canvas, int tMs) const {
    canvas.clear(SK_ColorTRANSPARENT);
    // The visualizer is a full-frame layer: the subtitle viewport transform does not move it.
    if (visualizer_ && visualizer_->visibleAt(tMs))
        visualizer_->draw(canvas, tMs, float(width_), float(height_),
                          [&](float alpha) { drawTitles(canvas, tMs, true, alpha); });
    if (lineBand_.image || !underlayLines_.empty()) {
        SkAutoCanvasRestore restoreBand(&canvas, !viewport_.isIdentity());
        if (!viewport_.isIdentity()) canvas.concat(viewport_);
        if (lineBand_.image) drawLineBands(canvas, tMs);
        // A lower row can leap into the row above. Paint these particles before
        // any text, while retaining their own row's page shift and animation.
        for (const auto index : underlayLines_) {
            const auto& line = lines_[index];
            if (!bodyLevel(line, tMs)) continue;
            const auto shift = line.translationAt(tMs);
            SkAutoCanvasRestore restore(&canvas, true);
            canvas.translate(shift.x(), shift.y());
            float opacity = 1.f;
            const bool textVisible = line.startMs <= tMs && tMs < line.endMs;
            if (textVisible) {
                const auto motion = line.animation.at(tMs, line.startMs, line.endMs, !line.splitEntry, !line.splitExit);
                const auto pose = lineMotionPose(motion, line.puddingInk, line.animation.puddingEm);
                if (pose.transformed) canvas.concat(pose.matrix);
                opacity = pose.opacity;
            }
            if (opacity <= 0.f) continue;
            // Oversized sprites, glow and custom strokes must not spill onto the text.
            auto clip = canvas.getLocalClipBounds();
            (line.vertical ? clip.fRight : clip.fBottom) = line.particleEdge - 1.f;
            if (clip.isEmpty()) continue;
            canvas.clipRect(clip);
            if (line.hasRaisedDrops && textVisible) {
                for (std::size_t i = 0; i < line.roleEffects.size(); ++i) {
                    const auto& fx = line.roleEffects[i];
                    if (!fx.drip.aboveText) continue;
                    const auto& cell = line.cells[i];
                    drawRoleDrop(canvas, fx, cell.path, {opacity}, int(i), tMs, wipeStart(cell), wipeEnd(cell),
                                 line.particleEdge, line.vertical);
                }
            }
            for (bool front : {false, true})
                drawSingParticles(canvas, line.underlayParticles, tMs, front, line.vertical, {}, {}, opacity);
        }
    }
    drawTitles(canvas, tMs, false, 1.f);
    SkAutoCanvasRestore restore(&canvas, !viewport_.isIdentity());
    if (!viewport_.isIdentity()) canvas.concat(viewport_);
    for (const auto& line : lines_)
        if (!line.title) drawTimedLine(canvas, line, tMs);
}

void PreparedScene::drawTitles(SkCanvas& canvas, int tMs, bool song, float alpha) const {
    for (const auto& line : lines_) {
        if (!line.title) break;
        if (line.titlePlacement.visualizerLayer != song) continue;
        if (line.titleWindows.empty()) {
            drawTimedLine(canvas, line, tMs);
            continue;
        }
        float crystalProgress = 0.f;
        const auto& place = line.titlePlacement;
        const float opacity = titleOpacity(line, tMs, &crystalProgress) * place.opacity * alpha;
        const bool positioned = place.scale != 1.f || place.x != 0.f || place.y != 0.f;
        SkAutoCanvasRestore restoreTitle(&canvas, positioned);
        if (positioned) {
            canvas.translate(place.x, place.y);
            canvas.scale(place.scale, place.scale);
        }
        if (opacity <= 0.f) releaseGlowCaches(line);
        else if (crystalProgress > 0.f) {
            const auto& crystal = line.visualEntry.kind == VisualExitKind::Crystal ? line.visualEntry : line.visualExit;
            drawVisualTransition(canvas, line, crystal, 0, crystalProgress, 64, opacity, tMs);
        }
        else drawLine(canvas, line, 0, true, opacity, tMs);
    }
}

void PreparedScene::drawTimedLine(SkCanvas& canvas, const Line& line, int tMs) const {
    const bool textVisible = line.startMs <= tMs && tMs < line.endMs;
    const int level = bodyLevel(line, tMs);
    if (level == 0) {
        // Cached halos are kept only for lines on screen.
        releaseGlowCaches(line);
        return;
    }
    if (textVisible) {
        const float entryPhase = line.visualEntry.entryProgress(tMs, line.startMs);
        const float exitPhase = line.visualExit.exitProgress(tMs, line.endMs);
        // 唱前只倒放动画相位，歌词颜色、滤镜和媒体贴图一直使用真实播放时间。
        const auto& effect = entryPhase > 0.f ? line.visualEntry : line.visualExit;
        if ((entryPhase > 0.f || exitPhase > 0.f) && effect.kind != VisualExitKind::Scramble) {
            drawVisualTransition(canvas, line, effect, tMs, std::max(entryPhase, exitPhase), level);
            return;
        }
    }
    if (level == 64) {
        drawLine(canvas, line, tMs, textVisible);
        return;
    }
    auto scratch = canvas.makeSurface(SkImageInfo::MakeN32Premul(width_, height_));
    if (!scratch) throw std::runtime_error("Skia noise surface allocation failed");
    auto& source = *scratch->getCanvas();
    source.clear(SK_ColorTRANSPARENT);
    drawLine(source, line, tMs, textVisible);
    auto image = scratch->makeImageSnapshot();
    if (!image) throw std::runtime_error("Skia noise surface snapshot failed");
    line.noise.composite(canvas, *image, level);
}

}
