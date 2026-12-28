#include "core/prepared_scene.h"
#include "character_halo.h"
#include "character_wipe.h"
#include "role_motion.h"
#include "role_ornaments.h"
#include "role_wipe.h"
#include "signal_transition.h"
#include "stroke_flash.h"
#include "wipe_front.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkPaint.h"
#include "include/effects/SkRuntimeEffect.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>
#include <string_view>

namespace subtitle::skia {
namespace {
// Move a whole reading on the existing canvas. No per-unit paths, surfaces
// or independent bounces for the kana of a single syllable.
class ReadingShift {
    std::optional<SkAutoCanvasRestore> restore_;
public:
    ReadingShift(SkCanvas& canvas, float dy) {
        if (dy != 0.f) {
            restore_.emplace(&canvas, true);
            canvas.translate(0.f, dy);
        }
    }
};

sk_sp<SkColorFilter> byteOpacityFilter(float opacityByte) {
    static const auto compiled = SkRuntimeEffect::MakeForColorFilter(SkString(R"(
        uniform float opacityByte;
        float4 main(float4 color) {
            float4 stored = floor(color * 255.0 + 0.5);
            return floor(stored * (opacityByte / 255.0) + 0.5) / 255.0;
        }
    )"));
    if (!compiled.effect) throw std::runtime_error("Skia 整行淡化滤镜无法编译");
    SkRuntimeColorFilterBuilder builder(compiled.effect);
    builder.uniform("opacityByte") = opacityByte;
    return builder.makeColorFilter();
}
}

void PreparedScene::drawLine(SkCanvas& canvas, const Line& line, int tMs, bool textVisible, float titleOpacity,
                             int mediaTimeMs, bool historySample) const {
    // Titles keep their wipe clock at zero, but their surfaces follow playback.
    const int materialTimeMs = line.titleWindows.empty() ? tMs : mediaTimeMs;
    // 在画笔、描边、阴影和滤镜之前替换字形。静止期直接复用原始单元。
    std::vector<Cell> scrambled;
    auto firstSymbol = line.cells.size();
    if (textVisible && !line.scramble.letters.empty()) {
        const float head = line.visualEntry.kind == VisualExitKind::Scramble
            ? line.visualEntry.entryProgress(tMs, line.startMs) : 0.f;
        const float tail = line.visualExit.kind == VisualExitKind::Scramble
            ? line.visualExit.exitProgress(tMs, line.endMs) : 0.f;
        if (head > 0.f || tail > 0.f)
            firstSymbol = line.scramble.apply(std::max(head, tail), head > 0.f ? tMs - line.startMs : line.endMs - tMs,
                                              line.cells, scrambled);
    }
    const auto& paintCells = scrambled.empty() ? line.cells : scrambled;
    SkPaint paint;
    paint.setAntiAlias(true);
    const auto animation = textVisible
        ? line.animation.at(tMs, line.startMs, line.endMs, !line.splitEntry, !line.splitExit)
        : LineAnimation::State{1.f, 0.f, 0.f};
    const auto placement = line.translationAt(tMs);
    const bool splitMotion = line.splitEntry || line.splitExit;
    const auto signalMotion = splitMotion
        ? line.animation.at(tMs, line.startMs, line.endMs, line.splitEntry, line.splitExit)
        : LineAnimation::State{1.f, 0.f, 0.f};
    const auto signalPose = lineMotionPose(signalMotion, line.puddingInk, line.animation.puddingEm);
    const auto paintShift = SkPoint::Make(animation.dx + signalMotion.dx + placement.x(),
                                          animation.dy + signalMotion.dy + placement.y());
    const auto drawSignal = [&](const CharacterTransformState& pose, auto draw) {
        if (pose.opacity <= 0.f) return;
        SkAutoCanvasRestore keep(&canvas, pose.transformed || pose.opacity < 1.f);
        if (pose.transformed) canvas.concat(pose.matrix);
        if (pose.opacity < 1.f) canvas.saveLayerAlphaf(nullptr, pose.opacity);
        draw();
    };
    SignalTransition signalTransition{line.characterFade, line.characterGeometry, line.singingScale,
                                      line.utopiaTransition, line.characterMotionCenter, line.startMs, line.endMs,
                                      int(line.cells.size())};
    const auto inheritedPose = [&](int time, const RoleEffect& fx) {
        const bool entry = line.splitEntry && fx.entry.effect == "inherit";
        const bool exit = line.splitExit && fx.exit.effect == "inherit";
        if (time == tMs && entry == line.splitEntry && exit == line.splitExit) return signalPose;
        return lineMotionPose(line.animation.at(time, line.startMs, line.endMs, entry, exit),
                              line.puddingInk, line.animation.puddingEm);
    };
    const bool decoratedLamp = line.shapeSignal && line.shapeSignal->decoration;
    const auto drawDecoratedLamp = [&] {
        const auto entry = line.animation.entryAt(tMs, line.startMs);
        SkAutoCanvasRestore restore(&canvas, true);
        canvas.translate(entry.dx, entry.dy);
        canvas.translate(placement.x(), placement.y());
        line.shapeSignal->draw(canvas, tMs, signalTransition, paintShift, entry.opacity);
    };
    const bool reverseDecoration = line.rubyGroups.empty() && (!line.glow.empty() || line.shadow.visible());
    const bool rtlRubyWithoutScale = !line.rubyGroups.empty() && !line.singingScale.active;
    const bool lowerReadingDecoration = !line.rubyGlows[1].empty()
        || (line.hasRubyShadow && std::ranges::any_of(line.rubyGroups, [](const auto& group) { return group.lower(); }));
    const bool ltrDecorationWithoutScale = !line.singingScale.active
        && (line.shadow.visible() || !line.cellShadows.empty() || line.hasRubyShadow || line.scanline.enabled);
    const bool plainGlowOpacity = line.animation.quantizeOpacity && (!line.glow.empty() || line.hasRubyGlow());
    const bool particleTransitionOpacity = line.characterGeometry.active() && !line.particles.empty();
    const bool fixedOpacity = plainGlowOpacity || particleTransitionOpacity || (!line.vertical && (line.wipeRightToLeft
        ? (reverseDecoration || rtlRubyWithoutScale) : (ltrDecorationWithoutScale || lowerReadingDecoration)));
    // Match the reference's fixed-point layer opacity before 8-bit blending.
    constexpr float opacitySteps = 4096.f;
    const float lineOpacity = fixedOpacity ? std::floor(animation.opacity * opacitySteps) / opacitySteps
                                           : animation.opacity;
    if (lineOpacity <= 0.f) {
        if (!historySample && decoratedLamp && textVisible)
            drawDecoratedLamp();
        return;
    }
    const auto sceneMatrix = canvas.getLocalToDevice();
    SkAutoCanvasRestore restore(&canvas, true);
    if (animation.dx != 0 || animation.dy != 0)
        canvas.translate(animation.dx, animation.dy);
    if (placement.x() != 0 || placement.y() != 0) canvas.translate(placement.x(), placement.y());
    if (animation.squash != 0.f && !line.puddingInk.isEmpty()) {
        // 整行在相同变换下绘制，扫色与注音保持对齐。上限抑制长句或长列的边缘位移。
        const auto& b = line.puddingInk;
        const float limit = .45f * line.animation.puddingEm;
        canvas.translate(b.centerX(), b.bottom());
        canvas.scale(1.f + animation.squash * std::min(.075f, limit / std::max(b.width(), 1.f)),
                     1.f - animation.squash * std::min(.18f, limit / std::max(b.height(), 1.f)));
        canvas.translate(-b.centerX(), -b.bottom());
    }
    const bool rubyGeometryPhase = line.rubyGeometryComposition
        && line.characterGeometry.inWindow(tMs, line.startMs, line.endMs);
    const bool hasParticleEntryGlow = line.particleEntryGlow != ParticleEntryGlow::None;
    const bool particleEntryGlow = hasParticleEntryGlow && line.characterGeometry.inEntryWindow(tMs, line.startMs);
    const bool sampledSymbols = line.particleEntryGlow == ParticleEntryGlow::SampledSymbols;
    const bool symbolEntryGlow = particleEntryGlow && sampledSymbols;
    const std::string_view exitKind = line.characterGeometry.exit;
    const std::string_view entryKind = line.characterGeometry.entry;
    const bool pairedSparkle = entryKind == "petal" && exitKind == "sparkle";
    auto sampledKind = exitKind == "note" || exitKind == "snow" || pairedSparkle ? exitKind : std::string_view{};
    auto quantizedKind = exitKind == "ripple" || pairedSparkle ? exitKind : std::string_view{};
    const bool snowEntry = line.rubyGeometryComposition && exitKind.empty()
        && (entryKind == "snow" || entryKind == "snow_solid");
    if (snowEntry) {
        sampledKind = entryKind;
        quantizedKind = entryKind;
    } else if (sampledSymbols) {
        sampledKind = entryKind;
        if (entryKind != "note") quantizedKind = entryKind;
    } else if (line.rubyGeometryComposition && exitKind.empty() && (entryKind == "note" || entryKind == "ripple")) {
        sampledKind = entryKind;
        if (entryKind == "ripple") quantizedKind = entryKind;
    } else if (hasParticleEntryGlow && entryKind == "feather") {
        sampledKind = entryKind;
    }
    const bool particleExitFade = rubyGeometryPhase && !line.particles.empty() && line.glow.empty() && !line.hasRubyGlow()
        && !line.shadow.visible() && !line.hasRubyShadow
        && line.characterGeometry.exitMs > 0 && tMs >= line.characterGeometry.exitStart(line.endMs);
    if (!textVisible) {
        if (particleExitFade)
            canvas.saveLayer(SkCanvas::SaveLayerRec(nullptr, nullptr, SkCanvas::kF16ColorType));
        drawSingParticles(canvas, line.particles, tMs, false, line.vertical, sampledKind, quantizedKind);
        drawSingParticles(canvas, line.particles, tMs, true, line.vertical, sampledKind, quantizedKind);
        return;
    }
    // Fade the composed line, preserving overlaps and translucent strokes.
    // Sheared characters leave the static paint bounds, so they fade in an unbounded layer.
    const bool geometry = line.characterGeometry.active();
    // The opacity-only character transition owns the entry window.
    const int fadeSide = line.characterFade.side(tMs, line.startMs, line.endMs);
    const auto characterFrame = line.characterMotion ? line.characterMotion->at(tMs) : CharacterMotion::Frame{};
    const auto usesUtopia = [&](int time, int side) {
        return (line.singingScale.active || line.utopiaTransition.active()) && side == 0
            && !(line.geometryOwnsPose && line.characterGeometry.inWindow(time, line.startMs, line.endMs));
    };
    const bool utopia = !characterFrame.active() && usesUtopia(tMs, fadeSide);
    const bool utopiaEntry = utopia && line.utopiaTransition.inEntryWindow(tMs, line.startMs);
    const bool rubyUtopiaEntry = utopiaEntry && !line.rubyGroups.empty();
    const bool fadeActive = fadeSide != 0;
    const bool lineSpins = fadeActive && (fadeSide < 0 ? line.characterFade.entryKind
                                                       : line.characterFade.exitKind) == CharacterFade::Kind::Spin;
    const bool rubyExitFade = fadeSide > 0 && line.characterFade.exitKind == CharacterFade::Kind::Fade
        && !line.rubyGroups.empty();
    const bool compositingSpin = fadeActive
        && std::ranges::any_of(line.rubyGroups, [](const auto& group) { return group.spins(); });
    const bool entrySpin = compositingSpin && fadeSide < 0
        && line.characterFade.entryKind == CharacterFade::Kind::Spin;
    const bool fadeBeforeSpin = compositingSpin && fadeSide < 0
        && line.characterFade.entryKind == CharacterFade::Kind::Fade;
    const bool compositingDrip = fadeActive
        && std::ranges::any_of(line.rubyGroups, [](const auto& group) { return group.drips(); });
    // Like the GPU, a spinning or dripping cell blurs its glow before taking its pose.
    const bool warpingLine = fadeActive && (fadeSide < 0 ? line.characterFade.entryKind
                                                         : line.characterFade.exitKind) != CharacterFade::Kind::Fade;
    const bool movingGlow = compositingSpin || compositingDrip || warpingLine || characterFrame.active();
    const bool pudding = line.singingScale.puddingStrength > 0.f;
    const SingingScale readingScale = pudding ? SingingScale{} : line.singingScale;
    const SingingScale rubyScale = utopia ? readingScale : SingingScale{};
    const bool hasRoles = !line.roleEffects.empty();
    const bool hasRoleStars = hasRoles && std::ranges::any_of(line.roleEffects, [](const RoleEffect& role) {
        return role.characterMotion && role.entry.effect == "star_drop";
    });
    // Role poses and ornaments can extend beyond the static line bounds.
    const bool movingCells = hasRoles || line.characterFade.transforms() || geometry || utopia || characterFrame.active();
    // Move the path independently of paint anchored to the line or canvas.
    const bool lineBodyShader = line.beforeGradient || line.afterGradient
        || line.images.body[0] || line.images.body[1];
    // Signals, particles and stroke flashes can extend outside the text paint bounds.
    const bool dynamicPaint = movingCells || line.volumeSignal || (line.shapeSignal && !decoratedLamp)
        || !line.particles.empty() || !line.fire.empty() || line.hasStrokeFlash || line.scanline.shape.guidingStar()
        || line.postFilters.lineBoil() != nullptr;
    // A glow composited into a layer is not cached: the blurred passes take
    // the layer's format, which the cache does not reproduce.
    bool layered = historySample;
    if ((lineOpacity < 1.f || line.isolateVerticalDecoration) && (dynamicPaint || !line.paintBounds.isEmpty())) {
        layered = true;
        const auto* bounds = dynamicPaint ? nullptr : &line.paintBounds;
        // Keep the same bounded destination-format layer at every opacity
        // for vertical decoration. Raster edge coverage depends on the target
        // origin when translucent outlines are composited over the shadow.
        if (!line.roleBodyPaints.empty() || !line.roleGlows.empty() || fixedOpacity) {
            // The GPU reference composites the paint stack into bytes,
            // then applies the 8-bit group opacity to its premultiplied pixels.
            SkPaint fade;
            fade.setColorFilter(byteOpacityFilter(std::round(lineOpacity * 255.f)));
            canvas.saveLayer(bounds, &fade);
        } else if (!line.vertical && (!line.glow.empty() || line.hasRubyGlow())) {
            // Keep the halo coverage and the line opacity at float precision
            // until the composed line is written to the 8-bit output.
            SkPaint fade;
            fade.setAlphaf(lineOpacity);
            canvas.saveLayer(SkCanvas::SaveLayerRec(bounds, &fade, SkCanvas::kF16ColorType));
        } else {
            canvas.saveLayerAlphaf(bounds, lineOpacity);
        }
    }
    const auto progressAt = [&](const Cell& cell, int time) {
        if (line.wipeRightToLeft && time <= (cell.wipePoints.empty() ? cell.startMs : cell.wipePoints.front().timeMs))
            return 0.f;
        if (cell.roleNoWipe.value_or(line.noWipe)) {
            // The existing GPU's Before phase wins at the initial sample,
            // including a zero-duration cell. Switch on the next sample.
            const int start = cell.wipePoints.empty() ? cell.startMs : cell.wipePoints.front().timeMs;
            if (time <= start) return 0.f;
            if (!cell.wipePoints.empty())
                return time >= cell.wipePoints.back().timeMs
                    ? cell.wipePoints.back().position : cell.wipePoints.front().position;
            return time >= cell.endMs ? 1.f : 0.f;
        }
        return !cell.wipePoints.empty()
            ? krok::subtitle::native::effects::wipePositionAt(cell.wipePoints, time)
            : (cell.endMs == cell.startMs ? (time >= cell.startMs ? 1.f : 0.f)
               : std::clamp(float(double(time) - cell.startMs) / float(double(cell.endMs) - cell.startMs), 0.f, 1.f));
    };
    // Cells are already in singing order; this flag only chooses the physical front.
    // Vertical lines wipe along y over the fixed cell box (reverse: bottom to top).
    const auto low = [&](const Cell& cell) { return line.vertical ? cell.top : cell.left; };
    const auto high = [&](const Cell& cell) { return line.vertical ? cell.bottom : cell.right; };
    const auto front = [&](const Cell& cell, float progress) {
        return line.wipeRightToLeft ? high(cell)-(high(cell)-low(cell))*progress
                                : low(cell)+(high(cell)-low(cell))*progress;
    };
    const auto band = [&](float from, float to) {
        return line.vertical ? SkRect::MakeLTRB(-1e6f, from, 1e6f, to) : SkRect::MakeLTRB(from, -1e6f, to, 1e6f);
    };
    // Vertical columns retain the local half-plane when the viewport rotates.
    const float wipeViewportHeight = line.vertical || viewport_.rectStaysRect() ? 0.f : float(height_);
    enum class Phase { Before, After, Wiping };
    struct State {
        float progress, edge;
        Phase phase;
        CharacterTransformState transform;
        std::optional<SkPath> animatedInk;
        bool rolePose;
        const SingingScale* rolePudding;
    };
    const auto puddingPose = [&](const CharacterTransformState& pose, int time, bool singing) {
        return pudding && pose.transformed && singing && !pose.utopiaExit
            && !line.utopiaTransition.inEntryWindow(time, line.startMs);
    };
    // Past star locations need exactly the same wipe and pose as the words,
    // but no glyph outlines, material filters or drawing work.
    const auto inheritedStage = [&](int time, bool singing, CharacterMotion::Frame effect, int done) {
        const auto side = line.characterFade.side(time, line.startMs, line.endMs);
        const bool leaving = effect.leaving() || side > 0
            || (line.characterGeometry.exitMs > 0 && time >= line.characterGeometry.exitStart(line.endMs))
            || (singing && line.utopiaTransition.leave && time > done);
        const bool entering = effect.entering() || side < 0
            || line.characterGeometry.inEntryWindow(time, line.startMs)
            || (singing && line.utopiaTransition.inEntryWindow(time, line.startMs));
        return leaving ? CharacterStage::Exit
            : entering ? CharacterStage::Entry : CharacterStage::Singing;
    };
    const auto cellAt = [&](std::size_t index, int time, bool singing, CharacterMotion::Frame effect) {
        const auto& cell = paintCells[index];
        float progress = progressAt(cell, time);
        float edge = front(cell, progress);
        if (cell.adjustedWipeEnd) {
            const int start = cell.wipePoints.front().timeMs, end = cell.wipePoints.back().timeMs;
            const Cell* next = index+1 < line.cells.size() ? &line.cells[index+1] : nullptr;
            const int followingEnd = next ? (next->wipePoints.empty() ? next->endMs : next->wipePoints.back().timeMs) : end;
            const bool wiping = (start < time && time < end && start != end)
                || (next && start < time && time < followingEnd && start != followingEnd);
            if (!wiping) {
                progress = time <= start ? 0.f : 1.f;
                edge = front(cell, progress);
            } else if (time > end && next) {
                // N3 delegates the finishing cell's clip to its following
                // cell (next in singing order) until that cell completes.
                edge = front(*next, progressAt(*next, time));
                const float covered = line.wipeRightToLeft ? high(cell)-edge : edge-low(cell);
                progress = std::clamp(covered/std::max(high(cell)-low(cell), 1.f), 0.f, 1.f);
            }
        }
        // The existing GPU's N3 phase classification, used only for paint order.
        const int start = wipeStart(cell), end = wipeEnd(cell);
        bool wiping = start < time && time < end && start != end;
        if (!wiping && index+1 < line.cells.size()) {
            const int followingEnd = wipeEnd(line.cells[index+1]);
            wiping = start < time && time < followingEnd && start != followingEnd;
        }
        bool rolePose = false;
        const SingingScale* rolePudding = nullptr;
        auto transform = [&] {
            if (hasRoles) {
                const auto& fx = line.roleEffects[index];
                const int done = line.followingDone.empty() ? end : line.followingDone[index];
                const auto stage = inheritedStage(time, singing, effect, done);
                if (auto pose = roleMotionAt(line, fx, int(index) - fx.runFirst, stage, time, cell.pivot,
                                             start, end, done, &rolePudding)) {
                    rolePose = true;
                    return *pose;
                }
            }
            if (effect.active()) return line.characterMotion->pose(effect, index);
            if (singing) {
                const int following = line.utopiaTransition.leave ? line.followingDone[index] : 0;
                const auto pose = line.utopiaTransition.at(time, line.startMs, int(index), int(line.cells.size()),
                                                           following, cell.pivot, line.singingScale, start, end);
                // Guides follow entry and exit, but keep their size during singing.
                if (cell.bitmap && !line.utopiaTransition.inEntryWindow(time, line.startMs) && !pose.utopiaExit) return CharacterTransformState{};
                return pose;
            }
            // Like the GPU, a zoom pulse keeps shrinking back while an exit
            // transition takes the cell (it multiplies into the exit pose).
            const auto zoom = line.singingScale.active && line.singingScale.zoomPulse
                ? line.singingScale.at(time, cell.startMs, cell.endMs, cell.pivot) : CharacterTransformState{};
            if (geometry && line.characterFade.side(time, line.startMs, line.endMs) == 0)
                return line.characterGeometry.at(time, line.startMs, line.endMs,
                                                 int(index), int(line.cells.size()), cell.pivot,
                                                 line.characterMotionCenter, false,
                                                 zoom.transformed ? zoom.matrix.getScaleX() : 1.f);
            auto faded = characterTransformAt(line.characterFade, time, line.startMs, line.endMs,
                                              int(index), int(line.cells.size()), cell.pivot);
            if (zoom.transformed && line.characterFade.side(time, line.startMs, line.endMs) > 0) {
                faded.matrix.preConcat(zoom.matrix);
                faded.transformed = true;
            }
            return faded;
        }();
        if (splitMotion) {
            const auto pose = inheritedPose(time, line.roleEffects[index]);
            transform.opacity *= pose.opacity;
            if (pose.transformed) {
                transform.matrix.postConcat(pose.matrix);
                transform.transformed = true;
                rolePose = true;
            }
        }
        if (rolePose && transform.transformed) {
            // Rotating around a distant origin (x, 0) would move the wipe off
            // the glyph. Sample its original front at the glyph's midline.
            const auto center = cell.path.getBounds().center();
            edge = line.vertical ? transform.matrix.mapPoint({center.x(), edge}).y()
                                 : transform.matrix.mapPoint({edge, center.y()}).x();
        } else if (line.vertical && time < end && puddingPose(transform, time, singing)) {
            edge = transform.matrix.mapPoint({0, edge}).y();
        }
        return State{progress, edge, wiping ? Phase::Wiping : (time <= start ? Phase::Before : Phase::After),
                     transform, {}, rolePose, rolePudding};
    };
    std::vector<State> states;
    states.reserve(line.cells.size());
    // Slow rebounds can overlap. Limit ruby lookups to moving cells and
    // attach the custom scanline only to the cell that is still wiping.
    std::size_t puddingBegin = line.cells.size(), puddingEnd = 0;
    std::optional<std::size_t> posedFront;
    bool movingRoleFront = false;
    SkRect posedGlowInk = SkRect::MakeEmpty();

    for (std::size_t index = 0; index < line.cells.size(); ++index) {
        const auto& cell = paintCells[index];
        auto& state = states.emplace_back(cellAt(index, tMs, utopia, characterFrame));
        const auto& transform = state.transform;
        if (state.rolePose && transform.transformed) {
            if (tMs >= wipeStart(cell) && tMs < wipeEnd(cell)) {
                movingRoleFront = true;
                if (!posedFront) posedFront = index;
            }
        }
        if ((state.rolePudding && transform.transformed) || (!state.rolePose && puddingPose(transform, tMs, utopia))) {
            puddingBegin = std::min(puddingBegin, index);
            puddingEnd = index + 1;
            if (tMs < wipeEnd(cell) && !posedFront) posedFront = index;
        }
        if (!cell.bitmap && transform.transformed && transform.opacity > 0
            && (state.rolePose || (hasRoles && (line.roleEffects[index].wave > 0.f || line.roleEffects[index].shine > 0.f))
                || cell.outline || cell.outerOutline || cell.bodyPaintIndex >= 0 || lineBodyShader
                || transform.glowAlpha > 0 || !line.glow.empty() || !line.roleGlows.empty() || line.hasStrokeFlash))
            state.animatedInk = cell.path.makeTransform(transform.matrix);
        if (state.rolePose && state.animatedInk && !line.glow.empty())
            posedGlowInk.join(state.animatedInk->getBounds());
    }
    std::vector<SingingFire::Frame> fire;
    if (!historySample && !line.fire.empty()) {
        fire.reserve(line.fire.size());
        for (std::size_t i = 0; i < line.fire.size(); ++i) {
            const bool whole = paintCells[i].roleNoWipe.value_or(line.noWipe);
            fire.push_back(line.fire[i].at(tMs, states[i].edge, line.vertical, line.wipeRightToLeft, whole));
        }
    }
    auto volumePose = signalPose;
    if (line.volumeSignal && line.volumeSignal->motion) {
        const auto& motion = *line.volumeSignal->motion;
        const auto& box = motion.bounds;
        const auto& fx = motion.effect;
        const auto stage = inheritedStage(tMs, utopia, characterFrame, fx.runEndMs);
        signalTransition.volumePose = roleMotionAt(line, fx, 0, stage, tMs,
            {box.left(), box.right(), box.centerY(), box.left(), box.right(), box.bottom()},
            fx.runStartMs, fx.runEndMs, fx.runEndMs);
        if (splitMotion) volumePose = inheritedPose(tMs, motion.effect);
    }
    const auto drawVolume = [&](VolumeSignal::Pass pass = VolumeSignal::Pass::Full) {
        drawSignal(volumePose, [&] { line.volumeSignal->draw(canvas, tMs, signalTransition, paintShift, pass); });
    };
    // The bars stay on the left; match the adjacent letter in either exit direction.
    if (characterFrame.leaving() && line.volumeSignal && !states.empty()) {
        const auto& adjacent = line.wipeRightToLeft ? states.back() : states.front();
        signalTransition.exitOpacity = adjacent.transform.opacity;
    }
    enum class Layer { OuterOutline, Outline, Body };
    using PhaseShaders = std::array<sk_sp<SkShader>, 2>;
    const auto inPhaseOrder = [&](auto&& paintCell) {
        for (std::size_t index = line.cells.size(); index > 0; --index)
            if (states[index-1].phase == Phase::Before) paintCell(index-1, Phase::Before);
        for (std::size_t index = 0; index < line.cells.size(); ++index)
            if (states[index].phase == Phase::After) paintCell(index, Phase::After);
        for (std::size_t index = 0; index < line.cells.size(); ++index)
            if (states[index].phase == Phase::Wiping) paintCell(index, Phase::Wiping);
    };
    const auto posedEdge = [&](const Cell& cell, const CharacterTransformState& transform, int time, bool singing) {
        const bool useCellProgress = cell.roleNoWipe.value_or(line.noWipe) || (singing && time <= wipeEnd(cell));
        const float ratio = transform.utopiaExit ? 1.f
            : useCellProgress ? progressAt(cell, time)
            : transformedWipeRatio(cell.wipePoints, cell.adjustedWipeEnd, wipeStart(cell), wipeEnd(cell), time);
        const float origin = singing && !line.rubyGroups.empty()
            ? line.rubySingingOrigin : std::min(line.cells.front().pivot.layoutLeft, line.cells.back().pivot.layoutLeft);
        return transformedWipeEdge(origin, transform.matrix.mapPoint({cell.pivot.inkLeft, 0}).x(),
            transform.matrix.mapPoint({cell.pivot.inkRight, 0}).x(), ratio, cell.pivot.wipePad, line.wipeRightToLeft);
    };
    const auto transformedEdge = [&](std::size_t index) {
        if (states[index].rolePose) return states[index].edge;
        auto owner = index;
        if (tMs > wipeEnd(line.cells[index]) && index + 1 < line.cells.size() && !line.cells[index + 1].path.isEmpty())
            owner = index + 1;
        if (states[owner].rolePose) return states[owner].edge;
        return posedEdge(line.cells[owner], states[owner].transform, tMs, utopia);
    };
    // bitmap_guide_schema=1: the existing GPU draws a bitmap guide (glow, then
    // image) in the body pass. A wiping guide clips each side around its own
    // box by the stroke pad; after its own clock the front is the next
    // outlined cell's front, else its own front extrapolated past the end.
    const auto drawBitmapGuide = [&](std::size_t index, bool transitionHalo = false) {
        const auto& cell = line.cells[index];
        const auto& guide = *cell.bitmap;
        if (!line.titleWindows.empty()) {
            if (!transitionHalo) guide.draw(canvas, false, titleOpacity, mediaTimeMs);
            return;
        }
        const auto& transform = states[index].transform;
        const float opacity = titleOpacity * transform.opacity;
        if (opacity <= 0) return;
        SkAutoCanvasRestore restore(&canvas, transform.transformed);
        if (transform.transformed) canvas.concat(transform.matrix);
        const auto draw = [&](bool after) {
            if (transitionHalo)
                guide.drawTransitionHalo(canvas, after, tMs, transform, line.characterGeometry.fontPx);
            else
                guide.draw(canvas, after, opacity, tMs);
        };
        const auto phase = states[index].phase;
        if (!guide.wipes() || phase != Phase::Wiping) {
            if (guide.wipes() && phase == Phase::Before && !line.bitmapClipInk.isEmpty()
                && tMs > wipeStart(line.cells.front())) {
                // Before tiles are still bounded by the owner's wipe once
                // singing has started in another cell of this column.
                const auto& ink = line.bitmapClipInk;
                const float pad = guide.clipPad();
                const bool rtl = line.wipeRightToLeft;
                const float start = line.vertical ? (rtl ? ink.bottom() : ink.top()) : (rtl ? ink.right() : ink.left());
                const float edge = lineWipeFront(line.cells, tMs, start, line.scanline.restingPad, rtl, line.vertical);
                if (!line.vertical && (rtl ? edge >= start : edge <= start)) {
                    draw(false);
                    return;
                }
                // Like the GPU, a horizontal row clips its unsung side to the line's ink and pad.
                const auto clip = line.vertical
                    ? SkRect::MakeLTRB(ink.left() - pad, rtl ? -1e6f : edge, ink.right() + pad, rtl ? edge : 1e6f)
                    : band(rtl ? ink.left() - pad : edge, rtl ? edge : ink.right() + pad);
                SkAutoCanvasRestore keep(&canvas, true);
                canvas.clipRect(clip, SkClipOp::kIntersect, true);
                draw(false);
                return;
            }
            draw(guide.wipes() && phase == Phase::After);
            return;
        }
        float edge = front(cell, progressAt(cell, tMs));
        if (guide.usesLineFront() && line.bitmapLineFrontOrigin) {
            // A guide displaced from the lyric row keeps its own box and takes
            // the owning line's wipe position while its before/after parts draw.
            edge = lineWipeFront(line.cells, tMs, *line.bitmapLineFrontOrigin, line.scanline.restingPad,
                                 line.wipeRightToLeft, line.vertical);
        } else if (tMs > wipeEnd(cell)) {
            if (index + 1 < line.cells.size() && !line.cells[index + 1].path.isEmpty()) {
                edge = front(line.cells[index + 1], progressAt(line.cells[index + 1], tMs));
            } else {
                auto points = cell.wipePoints;
                if (points.size() < 2) points = {{cell.startMs, 0.f}, {cell.endMs, 1.f}};
                std::size_t begin = 0;
                for (std::size_t i = points.size() - 1; i > 0; --i)
                    if (points[i - 1].timeMs <= tMs) { begin = i - 1; break; }
                const auto& from = points[begin];
                const auto& to = points[begin + 1];
                const int duration = cell.wipePoints.size() < 2 ? std::max(to.timeMs - from.timeMs, 1)
                                                                : to.timeMs - from.timeMs;
                edge = front(cell, duration == 0 ? to.position
                    : from.position + (to.position - from.position) * float(tMs - from.timeMs) / float(duration));
            }
        }
        const auto& box = guide.box();
        const float pad = guide.clipPad();
        for (const bool sung : {false, true}) {
            SkAutoCanvasRestore keep(&canvas, true);
            const bool leading = sung != line.wipeRightToLeft;
            const auto clip = line.vertical
                ? SkRect::MakeLTRB(box.left() - pad, leading ? box.top() - pad : edge,
                                  box.right() + pad, leading ? edge : box.bottom() + pad)
                : band(leading ? box.left() - pad : edge, leading ? edge : box.right() + pad);
            clipViewportWipe(canvas, clip, wipeViewportHeight, true);
            draw(sung);
        }
    };
    // A single cursor carries the trailing stripe across adjacent sung letters.
    const bool hasShine = hasRoles && std::ranges::any_of(line.roleEffects,
        [](const auto& fx) { return fx.shine > 0.f; });
    std::optional<float> shineCenter;
    float featherFront = 0.f;
    float featherLimit = 0.f;
    std::size_t featherSegFirst = 0;
    std::size_t featherSegLast = 0;
    if ((line.wipeFeather > 0.f || hasShine) && !line.cells.empty()) {
        // Follow the cell whose own clock covers the sample. The Wiping phase
        // above keeps a finished cell "wiping" until its follower ends (paint
        // order only); a timed blank follower (a sung pause before a space)
        // would then extrapolate the finished cell's front into the next glyph
        // and snap it back when that glyph starts.
        std::optional<std::size_t> activeIdx;
        for (std::size_t i = 0; i < line.cells.size(); ++i) {
            if (wipeStart(line.cells[i]) <= tMs && tMs < wipeEnd(line.cells[i])) {
                activeIdx = i;
                break;
            }
        }
        if (activeIdx && !line.cells[*activeIdx].roleNoWipe.value_or(line.noWipe)) {
            const std::size_t w = *activeIdx;
            const bool animFront = !line.vertical
                && (utopia || (line.transformedWipe && states[w].transform.transformed));
            featherFront = animFront ? transformedEdge(w) : states[w].edge;
            if (hasShine && !line.cells[w].path.isEmpty()) {
                const auto center = line.cells[w].path.getBounds().center();
                shineCenter = line.vertical ? center.x() : center.y();
            }
            featherSegFirst = w;
            while (featherSegFirst > 0
                   && wipeEnd(line.cells[featherSegFirst - 1]) >= wipeStart(line.cells[featherSegFirst]) - 1)
                --featherSegFirst;
            featherSegLast = w;
            while (featherSegLast + 1 < line.cells.size()
                   && wipeEnd(line.cells[featherSegLast]) >= wipeStart(line.cells[featherSegLast + 1]) - 1)
                ++featherSegLast;
            float segMin = low(line.cells[featherSegFirst]);
            float segMax = high(line.cells[featherSegFirst]);
            for (std::size_t i = featherSegFirst + 1; i <= featherSegLast; ++i) {
                segMin = std::min(segMin, low(line.cells[i]));
                segMax = std::max(segMax, high(line.cells[i]));
            }
            const float distStart = line.wipeRightToLeft ? (segMax - featherFront) : (featherFront - segMin);
            const float distEnd = line.wipeRightToLeft ? (featherFront - segMin) : (segMax - featherFront);
            featherLimit = std::max(0.f, std::min(distStart, distEnd));
        }
    }
    using PhaseFlags = std::array<bool, 2>;
    const auto animatedWipe = [&](const State& state, bool singing) {
        return !state.rolePose && !line.vertical && (singing || (line.transformedWipe && state.transform.transformed))
            && state.phase == Phase::Wiping;
    };
    const auto drawCell = [&](std::size_t index, Layer layer, const PhaseShaders& shaders, const PhaseFlags& glyph) {
        const auto& cell = paintCells[index];
        if (cell.bitmap) {
            if (layer == Layer::Body) drawBitmapGuide(index);
            return;
        }
        const auto& stroke = layer == Layer::OuterOutline ? cell.outerOutline : cell.outline;
        const bool drawOutline = layer != Layer::Body;
        if (drawOutline && !stroke) return;
        const auto& path = drawOutline ? stroke->path : cell.path;
        const auto& [progress, edge, phase, transform, animatedInk, rolePose, rolePudding] = states[index];
        const float opacity = transform.opacity * titleOpacity;
        if (opacity <= 0) return;
        // The outline can reach beyond the integer wipe padding, just as
        // the vertical glyph can reach beyond its fixed cell.
        const bool animatedClip = animatedWipe(states[index], utopia);
        const float clipEdge = animatedClip ? transformedEdge(index) : edge;
        const bool atFront = (line.vertical || drawOutline || animatedClip) && phase == Phase::Wiping;
        const bool before = !atFront && progress == 0;
        const bool after = !atFront && progress == 1;
        // The outer vector silhouette and protected rings move with the glyph.
        const bool poseStroke = drawOutline && animatedInk && (stroke->protectBody || stroke->poseWithGlyph);
        const bool separatePaths = drawOutline && (stroke->narrow || stroke->blurPad > 0 ||
            (layer == Layer::OuterOutline && stroke->protectBody && cell.outline && cell.outline->narrow));
        const auto basePaint = [&](bool sung) {
            auto shader = animatedInk ? poseGlyphShader(shaders[sung], glyph[sung], &transform.matrix)
                                      : shaders[sung];
            if (!sung || drawOutline || !shineCenter || index < featherSegFirst || index > featherSegLast
                || cell.roleNoWipe.value_or(line.noWipe))
                return shader;
            const auto& fx = line.roleEffects[index];
            if (fx.shine <= 0.f) return shader;
            const auto& box = (animatedInk ? *animatedInk : cell.path).getBounds();
            if ((line.vertical ? box.bottom() : box.right()) < featherFront - fx.em ||
                (line.vertical ? box.top() : box.left()) > featherFront + fx.em)
                return shader;
            return wipeShinePaint(shader ? shader : SkShaders::Color(cell.after), featherFront,
                                  *shineCenter, fx.em, fx.shine, line.vertical, line.wipeRightToLeft);
        };
        const auto phasePaint = [&](bool sung) {
            auto shader = basePaint(sung);
            if (fire.empty() || !fire[index].heat || layer == Layer::OuterOutline
                || (!sung && !cell.roleNoWipe.value_or(line.noWipe))) return shader;
            const auto solid = drawOutline ? (sung ? stroke->after : stroke->before)
                                           : (sung ? cell.after : cell.before);
            return fire[index].tint(std::move(shader), solid, drawOutline, animatedInk ? &transform.matrix : nullptr);
        };
        const auto draw = [&](bool sung, sk_sp<SkShader> split = nullptr) {
            const float width = drawOutline ? stroke->phaseWidth(sung) : 0.f;
            if (drawOutline && width <= 0) return;
            const auto& inkPath = drawOutline ? stroke->phasePath(sung) : cell.path;
            const auto posedStroke = poseStroke ? std::optional(inkPath.makeTransform(transform.matrix)) : std::nullopt;
            if (drawOutline && stroke->protectBody) {
                const auto& body = animatedInk ? *animatedInk : cell.path;
                canvas.clipPath(body, SkClipOp::kDifference, true);
                if (layer == Layer::OuterOutline && cell.outline && cell.outline->phaseWidth(sung) > 0) {
                    auto inner = cell.outline->phasePath(sung);
                    if (animatedInk)
                        inner = poseStroke ? inner.makeTransform(transform.matrix)
                                              : prepareOutlinePath(body, cell.outline->phaseWidth(sung));
                    canvas.clipPath(inner, SkClipOp::kDifference, true);
                }
            }
            // The path already has the pose. The canvas applies it to the shader
            // only in the unbaked path below.
            const auto shader = split ? std::move(split) : phasePaint(sung);
            paint.setMaskFilter(drawOutline ? stroke->blur[sung] : nullptr);
            paint.setShader(shader);
            paint.setColor(shader ? SK_ColorWHITE : drawOutline ? (sung ? stroke->after : stroke->before)
                                                               : (sung ? cell.after : cell.before));
            if (!drawOutline && hasRoleStars) {
                const auto& fx = line.roleEffects[index];
                const auto frame = fx.characterMotion ? fx.characterMotion->at(tMs) : CharacterMotion::Frame{};
                if (frame.entering()) {
                    paint.setColorFilter(fx.characterMotion->entryTint(frame, index - fx.runFirst));
                } else {
                    paint.setColorFilter(characterFrame.entering() && !rolePose
                        ? line.characterMotion->entryTint(characterFrame, index) : nullptr);
                }
            } else if (!drawOutline && characterFrame.entering())
                paint.setColorFilter(rolePose ? nullptr : line.characterMotion->entryTint(characterFrame, index));
            if ((particleExitFade || symbolEntryGlow) && opacity < 1.f && !transform.transformed && !shader && !paint.getMaskFilter()) {
                // Sample stroke coverage before applying the fixed-point fade.
                // Round the painted pass before blending it into the target.
                const float fixed = std::floor(opacity * opacitySteps) / opacitySteps;
                SkPaint fade;
                fade.setColorFilter(byteOpacityFilter(fixed * 255.f));
                drawSupersampledSolidPath(canvas, inkPath, paint, fade);
                return;
            }
            if (opacity < 1.f) paint.setAlphaf(paint.getAlphaf() * opacity);
            // Entry also needs consistent edge coverage once the paint
            // contributes more than one rounded alpha step.
            if ((rubyExitFade || (fadeBeforeSpin && opacity * 255.f >= 1.5f))
                && opacity < .125f && !transform.transformed && !shader && !paint.getMaskFilter()) {
                drawSamplePatternPath(canvas, inkPath, paint, true);
                return;
            }
            // Near the start of a spin, a one-byte change in edge coverage
            // can remove the only visible part of a letter from one target.
            if (animatedInk && !shader && !paint.getMaskFilter() && transform.opacity < .125f
                && (rubyUtopiaEntry || (entrySpin && drawOutline)
                    || (lineSpins && cell.outerOutline && cell.outerOutline->poseWithGlyph))) {
                const auto posed = posedStroke ? *posedStroke
                    : drawOutline ? prepareOutlinePath(*animatedInk, width) : *animatedInk;
                drawSamplePatternPath(canvas, posed, paint, true);
                return;
            }
            if (animatedInk) {
                if (posedStroke) canvas.drawPath(*posedStroke, paint);
                else if (drawOutline) drawFixedOutline(canvas, *animatedInk, paint, width);
                else drawPosedGlyphPath(canvas, *animatedInk, paint);
                return;
            }
            if (!transform.transformed) {
                canvas.drawPath(inkPath, paint);
                return;
            }
            canvas.concat(transform.matrix); // Clips stay in line space.
            drawPosedGlyphPath(canvas, inkPath, paint);
        };
        const bool whole = cell.roleNoWipe.value_or(line.noWipe);
        // Only the front is shared. Adjacent glyphs keep their own soft edge
        // even where their outlines overlap at a role boundary.
        const float featherHalf = std::min(featherLimit, cell.wipeFeather * .5f);
        const bool feather = !whole && featherHalf > 0.25f
            && index >= featherSegFirst && index <= featherSegLast;
        if (hasRoles && !whole && line.roleEffects[index].wave > 0.f && progress > 0.f && progress < 1.f) {
            const auto& role = line.roleEffects[index];
            // The next cell has its own clip. Flatten the wave at both edges
            // so the last unsung sliver never switches colour in a single frame.
            const float ramp = std::min(1.f, 4.f * std::min(progress, 1.f - progress));
            const float wave = role.wave * ramp * ramp * (3.f - 2.f * ramp);
            const auto& ink = animatedInk ? *animatedInk : cell.path;
            const auto center = ink.getBounds().center();
            const auto phaseShader = [&](bool sung, SkColor color) {
                auto shader = phasePaint(sung);
                return shader ? shader : SkShaders::Color(color);
            };
            SkAutoCanvasRestore keep(&canvas, true);
            const auto wavePaint = [&](sk_sp<SkShader> a, sk_sp<SkShader> b) {
                return roleWavePaint(std::move(a), std::move(b), clipEdge, line.vertical ? center.x() : center.y(),
                                     role.em, wave, tMs, line.vertical, line.wipeRightToLeft, feather ? featherHalf : 0.f);
            };
            auto left = phaseShader(false, drawOutline ? stroke->before : cell.before);
            auto right = phaseShader(true, drawOutline ? stroke->after : cell.after);
            if (!separatePaths) {
                draw(false, wavePaint(left, right));
            } else {
                // A single split shader cannot change the geometry. Composite the
                // two complementary wave masks in premultiplied colour.
                auto clear = SkShaders::Color(SK_ColorTRANSPARENT);
                canvas.saveLayer(nullptr, nullptr);
                canvas.save();
                draw(false, wavePaint(left, clear));
                canvas.restore();
                SkPaint plus;
                plus.setBlendMode(SkBlendMode::kPlus);
                canvas.saveLayer(nullptr, &plus);
                draw(true, wavePaint(clear, right));
            }
            return;
        }
        if (feather) {
            SkRect cellBox = poseStroke ? path.makeTransform(transform.matrix).computeTightBounds()
                : (animatedInk ? animatedInk->computeTightBounds() : path.computeTightBounds());
            if (!cellBox.isEmpty()) {
                const float extraPad = 4.f + (drawOutline ? stroke->blurPad : 0.f)
                    + (drawOutline && animatedInk && !poseStroke ? stroke->width : 0.f);
                cellBox.outset(extraPad, extraPad);
                const float boxLo = line.vertical ? cellBox.top() : cellBox.left();
                const float boxHi = line.vertical ? cellBox.bottom() : cellBox.right();
                if (boxLo < featherFront + featherHalf && boxHi > featherFront - featherHalf) {
                    SkAutoCanvasRestore outerRestore(&canvas, false);
                    canvas.saveLayer(&cellBox, nullptr);
                    {
                        SkAutoCanvasRestore r0(&canvas, false);
                        canvas.saveLayer(&cellBox, nullptr);
                        draw(false);
                        applyWipeFeatherMask(canvas, cellBox, featherFront, featherHalf, false,
                                             line.vertical, line.wipeRightToLeft);
                    }
                    {
                        SkPaint plusPaint;
                        plusPaint.setBlendMode(SkBlendMode::kPlus);
                        SkAutoCanvasRestore r1(&canvas, false);
                        canvas.saveLayer(&cellBox, &plusPaint);
                        draw(true);
                        applyWipeFeatherMask(canvas, cellBox, featherFront, featherHalf, true,
                                             line.vertical, line.wipeRightToLeft);
                    }
                    return;
                }
            }
        }
        // Each phase owns its wipe clip, including the viewport's device bounds.
        if ((before || after) && wipeViewportHeight == 0.f) {
            SkAutoCanvasRestore restore(&canvas, true);
            draw(after);
            return;
        }
        // Most frames have just one active glyph. Rasterize each of its
        // layers once, with no offscreen surface and no moving path clip.
        const auto matrix = canvas.getTotalMatrix();
        if (!separatePaths && !before && !after && !transform.transformed && opacity == 1.f && matrix.isTranslate()) {
            SkAutoCanvasRestore restore(&canvas, drawOutline && stroke->protectBody);
            const auto cut = localWipeEdge(matrix, clipEdge, line.vertical);
            auto split = hardWipePaint(path.getBounds(), cut, line.vertical, line.wipeRightToLeft,
                shaders[0], drawOutline ? stroke->before : cell.before,
                phasePaint(true), drawOutline ? stroke->after : cell.after);
            draw(split.sung, std::move(split.shader));
            return;
        }
        if (!after) {
            canvas.save();
            clipViewportWipe(canvas, line.wipeRightToLeft
                ? band(-1e6f, before ? 1e6f : clipEdge)
                : band(before ? -1e6f : clipEdge, 1e6f),
                wipeViewportHeight);
            draw(false);
            canvas.restore();
        }
        if (!before) {
            canvas.save();
            clipViewportWipe(canvas, line.wipeRightToLeft
                ? band(after ? -1e6f : clipEdge, 1e6f)
                : band(-1e6f, after ? 1e6f : clipEdge),
                wipeViewportHeight);
            draw(true);
            canvas.restore();
        }
    };
    // Overlapping cells follow the existing GPU's per-character phase order:
    // unsung cells last-to-first, then sung cells, then wiping cells on top.
    // Each cell's own clip and colors are unchanged; only stacking differs.
    const auto drawLayer = [&](Layer layer, const ImageFill (&images)[2], const MaterialPaint (&materials)[2],
                               PhaseShaders shaders) {
        // Material scope sets the pattern's rest coordinates. Each moving cell
        // carries its own slice even when the pattern spans the whole line.
        const auto resolve = [&](PhaseShaders& pair, const auto& tiles, const auto& surfaces, PhaseFlags follows) {
            for (std::size_t phase = 0; phase < pair.size(); ++phase) {
                if (tiles[phase]) {
                    pair[phase] = tiles[phase].shaderAt(canvas.getTotalMatrix());
                    follows[phase] = false;
                } else if (surfaces[phase]) {
                    pair[phase] = surfaces[phase].shaderAt(materialTimeMs);
                    follows[phase] = true;
                }
            }
            return follows;
        };
        const auto lineGlyph = resolve(shaders, images, materials, {});
        std::vector<PhaseShaders> roles;
        std::vector<PhaseFlags> roleGlyph;
        if (!line.roleBodyPaints.empty()) {
            roles.reserve(line.roleBodyPaints.size());
            roleGlyph.reserve(line.roleBodyPaints.size());
            for (const auto& paint : line.roleBodyPaints) {
                auto pair = layer == Layer::Body ? paint.gradients
                    : layer == Layer::Outline ? paint.outlineGradients : paint.outerGradients;
                const auto& roleImages = layer == Layer::Body ? paint.images.body
                    : layer == Layer::Outline ? paint.images.outline : paint.images.outer;
                const auto& roleMaterials = layer == Layer::Body ? paint.materials.body
                    : layer == Layer::Outline ? paint.materials.outline : paint.materials.outer;
                roleGlyph.push_back(resolve(pair, roleImages, roleMaterials, paint.glyphSpace[std::size_t(layer)]));
                roles.push_back(std::move(pair));
            }
        }
        inPhaseOrder([&](std::size_t index, Phase) {
            const int paint = line.cells[index].bodyPaintIndex;
            if (roles.empty() || paint < 0) drawCell(index, layer, shaders, lineGlyph);
            else drawCell(index, layer, roles[paint], roleGlyph[paint]);
        });
    };
    if (hasRoles && !historySample) {
        for (std::size_t i = 0; i < line.roleEffects.size(); ++i) {
            const auto& cell = paintCells[i];
            drawRoleOrnaments(canvas, line.roleEffects[i], cell.path, states[i].transform, int(i), tMs,
                              wipeStart(cell), wipeEnd(cell), line.startMs, line.endMs);
        }
    }
    if (!historySample && !line.particles.empty())
        drawSingParticles(canvas, line.particles, tMs, false, line.vertical, sampledKind, quantizedKind);
    for (std::size_t i = 0; i < fire.size(); ++i) {
        const auto& transform = states[i].transform;
        if (!fire[i].plume || transform.opacity <= 0.f) continue;
        SkAutoCanvasRestore restore(&canvas, true);
        if (transform.transformed) canvas.concat(transform.matrix);
        SkPaint plume;
        plume.setShader(fire[i].plume);
        plume.setAlphaf(transform.opacity * titleOpacity);
        canvas.drawRect(fire[i].bounds, plume);
    }
    if (!historySample && (hasRoles || (geometry && line.characterGeometry.hasHalo()))) {
        for (std::size_t i = 0; i < line.cells.size(); ++i) {
            const auto& state = states[i];
            if (state.transform.opacity <= 0 || state.transform.glowAlpha <= 0) continue;
            if (line.cells[i].bitmap)
                drawBitmapGuide(i, true);
            else
                drawCharacterHalo(canvas, state.animatedInk ? *state.animatedInk : paintCells[i].path,
                                  state.transform, state.rolePose ? line.roleEffects[i].em : line.characterGeometry.fontPx);
        }
        if (line.volumeSignal && line.characterGeometry.hasHalo())
            line.volumeSignal->drawTransitionHalo(canvas, tMs, signalTransition);
    }
    const auto readingShift = [&](const PreparedWipeGroup& group) {
        if (!puddingEnd || group.lower()) return 0.f;
        const auto span = group.puddingSpan() ? group.puddingSpan() : group.roleSpan();
        if (!span) return 0.f;
        const auto [first, last] = *span;
        float shift = 0.f;
        for (auto i = std::max(first, puddingBegin); i <= last && i < puddingEnd; ++i) {
            const auto& pose = states[i].transform;
            if (!pose.transformed || pose.utopiaExit) continue;
            const auto* scale = states[i].rolePudding;
            if (!scale && (states[i].rolePose || !group.puddingSpan())) continue;
            if (!scale) scale = &line.singingScale;
            const auto& cell = line.cells[i];
            if (cell.path.isEmpty()) continue;
            // Follow the top edge fully on stretch to protect the gap. On
            // compression the reading trails slightly, like a softer spring.
            const float height = std::max(0.f, cell.pivot.baseline - cell.path.getBounds().top());
            const float dy = height * (1.f - pose.matrix.getScaleY());
            if (first == last || (scale->puddingSpeedPct >= 100 && scale->puddingStrength <= 1.5f))
                return dy > 0.f ? .4f * dy : dy;
            // On strong or overlapping bounces a shared reading needs to
            // clear both the tallest moving character and its still neighbors.
            shift = std::min(shift, dy);
        }
        return shift;
    };
    const auto readingOwner = [&](const PreparedWipeGroup& group) {
        if (group.fadeOwner() || !hasRoles || !group.roleSpan()) return group.fadeOwner();
        return std::optional(group.roleSpan()->first);
    };
    // Move the reading and its clip together. For individually bouncing
    // characters under one reading, follow the highest moving ink as a unit.
    const auto readingRole = [&](const PreparedWipeGroup& group) -> std::optional<SkMatrix> {
        if (!hasRoles) return std::nullopt;
        const auto owner = readingOwner(group);
        if (!owner || !states[*owner].rolePose) return std::nullopt;
        const auto& pose = states[*owner].transform;
        const auto& fx = line.roleEffects[*owner];
        // Pudding lifts the full upper reading without stretching it. Romanization stays put.
        if (states[*owner].rolePudding) return SkMatrix::Translate(0.f, readingShift(group));
        if (group.roleSpan() && fx.sing.scope == "cell") {
            const auto [first, last] = *group.roleSpan();
            if (last > first && tMs >= wipeStart(line.cells[first]) && tMs < wipeEnd(line.cells[last])) {
                float shift = 0.f;
                for (auto i = first; i <= last; ++i) {
                    if (!states[i].rolePose || !states[i].animatedInk) continue;
                    const auto& ink = line.cells[i].path.getBounds();
                    const auto& moved = states[i].animatedInk->getBounds();
                    shift = group.lower() ? std::max(shift, moved.bottom() - ink.bottom())
                                          : std::min(shift, moved.top() - ink.top());
                }
                return SkMatrix::Translate(0, shift);
            }
        }
        return pose.matrix;
    };
    const auto rubyOpacity = [&](const PreparedWipeGroup& group) {
        const auto owner = readingOwner(group);
        if (owner && *owner >= firstSymbol) return 0.f;
        return owner ? states[*owner].transform.opacity : 1.f;
    };
    const auto rubyEntryScale = [&](const PreparedWipeGroup& group) -> std::optional<float> {
        if (const auto owner = group.fadeOwner(); rubyUtopiaEntry && owner)
            return states[*owner].transform.matrix.getScaleX();
        return std::nullopt;
    };
    const auto rubyPose = [&](const PreparedWipeGroup& group) {
        if (auto role = readingRole(group)) return *role;
        const auto owner = group.fadeOwner();
        if ((characterFrame.active() || rubyGeometryPhase) && owner) return states[*owner].transform.matrix;
        if (fadeActive && owner && group.drips() && states[*owner].transform.transformed)
            return states[*owner].transform.matrix;
        return fadeActive && owner ? group.spinMatrix(states[*owner].transform) : SkMatrix::I();
    };
    // Accumulate faint fill, outline and halo contributions before rounding
    // the final pixel to the destination's 8-bit channels.
    const bool hasGlow = !line.glow.empty() || !line.roleGlows.empty() || line.hasRubyGlow();
    const bool utopiaExitGlow = line.utopiaTransition.leave
        && (line.hasRubyGlow() || !line.bodyGlowTransitionBounds.isEmpty());
    const bool opacityTransition = (line.characterFade.active() || rubyGeometryPhase || utopiaExitGlow || characterFrame.active())
        && (hasGlow || !line.rubyGroups.empty())
        && std::ranges::any_of(states, [](const State& state) {
            return state.transform.opacity > 0.f && state.transform.opacity < 1.f;
        });
    // At the tail, each halo contributes only a few alpha steps, so a
    // difference in the blur source's rounding can change the visible edge.
    const bool canonicalFadeGlow = (rubyExitFade || symbolEntryGlow) && hasGlow
        && std::ranges::none_of(states, [](const State& state) { return state.transform.opacity > .02f; });
    const bool canonicalUtopiaGlow = rubyUtopiaEntry && hasGlow
        && std::ranges::none_of(states, [](const State& state) { return state.transform.opacity > .125f; });
    const bool reverseSingingGlow = utopia && line.wipeRightToLeft && !line.vertical && line.rubyGroups.empty();
    const auto glowOpacity = [=](float opacity) {
        return canonicalFadeGlow ? std::floor(opacity * opacitySteps) / opacitySteps : opacity;
    };
    // Accumulate contributions of at most one rounded alpha step before
    // quantizing the complete stack.
    const bool subByteFade = canonicalFadeGlow && std::ranges::none_of(states, [](const State& state) {
        return state.transform.opacity * 255.f >= 1.5f;
    });
    if (opacityTransition && !characterFrame.leaving() && !particleExitFade && !particleEntryGlow && (!rubyExitFade || subByteFade)) {
        // Volume bars and plain lamps are drawn inside this layer but lie outside the text paint bounds.
        const bool signalsInLayer = line.volumeSignal || (line.shapeSignal && !decoratedLamp);
        const auto* bounds = hasRoles || characterFrame.active() || line.characterFade.transforms() || rubyGeometryPhase || utopiaExitGlow || signalsInLayer
            ? nullptr : &line.paintBounds;
        layered = true;
        canvas.saveLayer(SkCanvas::SaveLayerRec(bounds, nullptr, SkCanvas::kF16ColorType));
    }
    // Sample the line at absolute earlier times, independent of playback order.
    // The surrounding particles and lamps belong to the current frame.
    using Pass = PostFilterChain::Pass;
    const auto* echo = historySample ? nullptr : line.postFilters.afterimage();
    const float echoGain = echo ? echo->strength * echo->envelopeAt(tMs, line.startMs, line.endMs) : 0.f;
    const int spacing = echo ? int(std::lround(16.f + 104.f * echo->param)) : 0;
    const bool accumulate = echoGain > 0.f && tMs - spacing >= line.startMs;
    const auto pass = historySample || accumulate ? Pass::HistoryInput : Pass::Full;
    auto filter = line.postFilters.imageFilter(tMs, line.startMs, line.endMs, line.bodyInk.center(), pass);
    auto tail = accumulate ? line.postFilters.imageFilter(tMs, line.startMs, line.endMs, line.bodyInk.center(),
                                                         Pass::HistoryOutput) : nullptr;
    // Only bound lines whose entire filter input fits the prepared paint box.
    // The history may include an earlier pose even if this frame is stationary.
    std::optional<SkAutoCanvasRestore> filterClip;
    if ((filter || accumulate) && !historySample && !line.paintBounds.isEmpty() && !movingCells
        && !line.volumeSignal && !line.hasStrokeFlash && !line.scanline.shape.guidingStar() && !line.scanline.energyPulse && !line.postFilters.lineBoil()
        && PostFilterLayer::supportsBounds(canvas)
        && (!accumulate || (!line.animation.active() && line.translations.empty()
                            && !line.singingScale.active && !line.utopiaTransition.active()
                            && std::ranges::all_of(line.postFilters.filters, [](const auto& f) {
                                return f.trigger == PostFilterTrigger::Always;
                            })))) {
        const auto& matrix = canvas.getTotalMatrix();
        const float margin = 2.f + line.postFilters.extraReach()
            + (filter ? PostFilterLayer::filterReach(*filter, matrix) : 0)
            + (tail ? PostFilterLayer::filterReach(*tail, matrix) : 0);
        filterClip.emplace(&canvas, true);
        canvas.clipRect(line.paintBounds.makeOutset(margin, margin));
    }
    std::optional<PostFilterLayer> historyOutput;
    std::optional<SkAutoCanvasRestore> accumulation;
    if (accumulate) {
        if (tail) historyOutput.emplace(canvas, std::move(tail), line.postFilters.extraReach());
        accumulation.emplace(&canvas, false);
        canvas.saveLayer(SkCanvas::SaveLayerRec(nullptr, nullptr, SkCanvas::kF16ColorType));
        SkPaint weight;
        weight.setBlendMode(SkBlendMode::kPlus);
        float current = 1.f;
        int previous = tMs;
        for (const float contribution : {0.25f, 0.14f, 0.07f}) {
            previous -= spacing;
            if (previous < line.startMs) break;
            const float amount = contribution * echoGain;
            current -= amount;
            SkAutoCanvasRestore sample(&canvas, true);
            canvas.setMatrix(sceneMatrix);
            weight.setAlphaf(amount);
            canvas.saveLayer(nullptr, &weight);
            drawLine(canvas, line, previous, true, titleOpacity, mediaTimeMs, true);
        }
        weight.setAlphaf(current);
        canvas.saveLayer(nullptr, &weight);
        layered = true;
    }
    std::optional<PostFilterLayer> postFilterRestore;
    // 手绘跳线单独描出正文和音量柱的外缘，其余滤镜按列表顺序处理整句。
    auto boilFilter = line.postFilters.lineBoilFilter(tMs, line.startMs, line.endMs);
    if (filter) postFilterRestore.emplace(canvas, std::move(filter), line.postFilters.extraReach());
    // Tint only this line, below the returning star or the flame and smoke.
    // Its color layer also provides the F16 surface needed for the staggered fade.
    std::optional<PostFilterLayer> exitLayer;
    if (characterFrame.exit > 0.f && std::ranges::any_of(states, [](const State& s) { return s.transform.opacity > 0.f; })) {
        exitLayer.emplace(canvas, line.characterMotion->exitTint(characterFrame), 0.f, PostFilterLayer::Mode::TintF16);
        layered = true;
    }
    // Draw shadows underneath glows so soft/dark shadows do not darken bright outer halos.
    const bool posedShadow = utopia || (titleOpacity >= 1.f
        && std::ranges::any_of(states, [](const State& state) {
            return state.transform.transformed || state.transform.opacity < 1.f;
        }));
    if (posedShadow && (line.shadow.visible() || !line.cellShadows.empty())) {
        // The posed shadow clips on the line's physical wipe side (horizontal too).
        const bool reverse = line.wipeRightToLeft;
        line.shadow.drawAnimated(canvas, paintCells, tMs, [&](std::size_t index) {
            const auto& state = states[index];
            if (!line.vertical) {
                const auto phase = horizontalShadowPhase(line.cells[index], tMs, line.noWipe);
                return StaticShadow::WipePose{state.transform, phase == ShadowPhase::Before,
                    phase == ShadowPhase::Wiping ? std::optional<float>(transformedEdge(index)) : std::nullopt};
            }
            return StaticShadow::WipePose{state.transform, state.phase == Phase::Before,
                state.phase == Phase::Wiping
                    ? std::optional<float>(state.edge) : std::nullopt};
        }, line.vertical, reverse, line.cellShadows);
    } else if (!line.titleWindows.empty() && (line.shadow.visible() || !line.cellShadows.empty())) {
        // Resolve title shadow materials separately without advancing their wipe.
        const auto animatedShadow = [&](StaticShadow shadow) {
            for (auto* state : {&shadow.before, &shadow.after}) {
                if (!state->material) continue;
                state->shader = state->material.shaderAt(materialTimeMs);
                state->material = {};
                state->glyphShader = true;
            }
            return shadow;
        };
        auto shadow = animatedShadow(line.shadow);
        std::vector<StaticShadow> cellShadows;
        cellShadows.reserve(line.cellShadows.size());
        for (const auto& cell : line.cellShadows) cellShadows.push_back(animatedShadow(cell));
        shadow.draw(canvas, paintCells, tMs, line.decorationInk, line.vertical, line.wipeRightToLeft,
                    titleOpacity, line.noWipe, cellShadows);
    } else {
        line.shadow.draw(canvas, paintCells, tMs, line.decorationInk, line.vertical, line.wipeRightToLeft,
                         titleOpacity, line.noWipe, line.cellShadows);
    }
    if (line.hasRubyShadow) for (const auto& group : line.rubyGroups) {
        if (auto role = readingRole(group)) {
            SkAutoCanvasRestore keep(&canvas, true);
            canvas.concat(*role);
            group.drawShadow(canvas, tMs, {}, line.rubySingingOrigin, {rubyOpacity(group)});
            continue;
        }
        ReadingMotion motion;
        if (const auto owner = group.utopiaExitOwner(); owner && tMs > line.followingDone[*owner]) {
            motion.exit = &line.utopiaTransition;
            motion.followingDone = line.followingDone[*owner];
        } else {
            motion.opacity = rubyOpacity(group);
            motion.pose = rubyPose(group);
            motion.entryScale = rubyEntryScale(group);
            if (const auto owner = group.fadeOwner(); rubyGeometryPhase && owner) {
                const auto& pivot = line.cells[*owner].pivot;
                motion.ownerPivot = {(pivot.layoutLeft + pivot.layoutRight) * .5f, pivot.centerY};
            }
        }
        ReadingShift shift(canvas, readingShift(group));
        group.drawShadow(canvas, tMs, readingScale, line.rubySingingOrigin, motion);
    }
    // Tracking and wave restore static glow as each unit settles. Spin keeps
    // a separate blurred source for moving glyphs.
    const auto drawRubyGlow = [&](const PreparedGlow& layer, const std::vector<std::size_t>& readings) {
        if (!layer.visible(false) && !layer.visible(true)) return;
        const auto usesStaticGlow = [&](std::size_t index) {
            const auto& group = line.rubyGroups[index];
            return rubyPose(group).isIdentity() && rubyOpacity(group) > 0.f;
        };
        SkRect transitionBounds = SkRect::MakeEmpty();
        if (line.utopiaTransition.leave)
            for (const auto index : readings) transitionBounds.join(line.rubyGroups[index].inkBounds());
        if (puddingEnd)
            for (const auto index : readings) {
                const auto& group = line.rubyGroups[index];
                const float dy = readingShift(group);
                if (dy != 0.f) transitionBounds.join(group.inkBounds().makeOffset(0.f, dy));
            }
        const auto source = std::ranges::any_of(readings, usesStaticGlow)
            ? layer.createSource(canvas, transitionBounds, canonicalFadeGlow) : PreparedGlow::Source{};
        if (source.surface) {
            for (const auto index : readings) {
                if (!usesStaticGlow(index)) continue;
                const auto& group = line.rubyGroups[index];
                const bool role = readingRole(group).has_value();
                const auto owner = role ? std::nullopt : group.utopiaExitOwner();
                const int done = owner ? line.followingDone[*owner] : 0;
                ReadingShift shift(*source.surface->getCanvas(), role ? 0.f : readingShift(group));
                // Matching blur passes share a source. Compositing blurred
                // halves separately creates a dark stripe at the wipe edge.
                for (bool after : {false, true}) {
                    if (!layer.visible(after)) continue;
                    group.drawGlowSource(*source.surface->getCanvas(), layer, tMs, after,
                                         role ? SingingScale{} : rubyScale, line.rubySingingOrigin, glowOpacity(rubyOpacity(group)),
                                         owner && tMs > done ? &line.utopiaTransition : nullptr, done,
                                         role ? std::nullopt : rubyEntryScale(group));
                }
            }
            if (canonicalFadeGlow || canonicalUtopiaGlow) layer.compositeCanonical(canvas, source);
            else layer.composite(canvas, source, rubyUtopiaEntry, compositingSpin);
        }
        for (const auto index : readings) {
            const auto& group = line.rubyGroups[index];
            if (const auto pose = rubyPose(group); !pose.isIdentity() && (!rubyGeometryPhase || readingRole(group))) {
                for (bool after : {false, true})
                    if (layer.visible(after))
                        group.compositeTransformedGlow(canvas, layer, tMs, after, rubyOpacity(group), pose);
            }
        }
    };
    for (const auto& lane : line.rubyGlows)
        for (const auto& group : lane)
            for (const auto& layer : group.phases) drawRubyGlow(layer, group.readings);
    // Like the GPU, a cell posed by a shape transition leaves the grouped glow
    // and has no glow of its own; opacity-only (particle) transitions keep it.
    const std::string_view activeGeometryKind = !line.characterGeometry.active() ? std::string_view{}
        : line.characterGeometry.inEntryWindow(tMs, line.startMs) ? entryKind
        : line.characterGeometry.inWindow(tMs, line.startMs, line.endMs) ? exitKind : std::string_view{};
    const bool shapeTransition = activeGeometryKind == "tracking_in" || activeGeometryKind == "wave_in"
        || activeGeometryKind == "glow_in" || activeGeometryKind == "stretch_in"
        || activeGeometryKind == "scatter_out" || activeGeometryKind == "converge_out"
        || activeGeometryKind == "glow_out" || activeGeometryKind == "stretch_out"
        || activeGeometryKind == "flame" || activeGeometryKind == "random_zoom";
    for (const auto& group : line.roleGlows) {
        for (const auto& layer : group.phases) {
            const bool before = layer.visible(false), after = layer.visible(true);
            if (!before && !after) continue;
            const auto visible = [before, after](const State& state) {
                return state.transform.opacity > 0 && ((before && state.phase != Phase::After)
                    || (after && state.phase != Phase::Before));
            };
            // Spinning and dripping cells blur their role glow before taking their pose;
            // cells posed by a shape transition have no glow (as in the GPU).
            const auto moving = [&](const State& state) { return movingGlow && state.transform.transformed; };
            const auto grouped = [&](const State& state) {
                return visible(state) && !moving(state) && !(shapeTransition && state.transform.transformed);
            };
            if (std::ranges::any_of(group.cells, [&](std::size_t index) { return grouped(states[index]); })) {
                // Like the GPU's per-style glow group, a posed cell's halo stays inside the
                // rest boxes of the group's visible cells (a Utopia exit flies out of them).
                SkRect content = SkRect::MakeEmpty();
                bool posed = false;
                for (const auto index : group.cells) {
                    if (!grouped(states[index])) continue;
                    posed |= states[index].transform.transformed;
                    if (!paintCells[index].path.isEmpty()) content.join(paintCells[index].path.computeTightBounds());
                    if (states[index].rolePose && states[index].animatedInk)
                        content.join(states[index].animatedInk->getBounds());
                }
                const auto source = layer.createSource(canvas, posed ? content : line.bodyGlowTransitionBounds);
                if (source.surface) {
                    for (std::size_t local = 0; local < group.cells.size(); ++local) {
                        const auto index = group.cells[local];
                        const auto& state = states[index];
                        if (!grouped(state)) continue;
                        const auto edge = state.phase == Phase::Wiping
                            ? std::optional(utopia ? transformedEdge(index) : state.edge) : std::nullopt;
                        const auto* ink = state.animatedInk ? &*state.animatedInk
                            : index >= firstSymbol ? &paintCells[index].path : nullptr;
                        // Role glows clip on the line's physical wipe side, like the line glow.
                        const auto draw = [&](bool sung) {
                            layer.drawCell(*source.surface->getCanvas(), local, sung, edge, ink,
                                           state.transform.opacity * titleOpacity, line.vertical, line.wipeRightToLeft,
                                           false, ink ? &state.transform.matrix : nullptr);
                        };
                        if (before && state.phase != Phase::After) draw(false);
                        if (after && state.phase != Phase::Before) draw(true);
                    }
                    layer.composite(canvas, source);
                }
            }
            for (std::size_t local = 0; local < group.cells.size(); ++local) {
                const auto& state = states[group.cells[local]];
                if (!visible(state) || !moving(state)) continue;
                const auto edge = state.phase == Phase::Wiping ? std::optional(state.edge) : std::nullopt;
                const bool sung = state.phase == Phase::After || (edge && after);
                layer.compositeTransformedCell(canvas, local, sung, edge, state.transform.matrix,
                                               state.transform.opacity * titleOpacity);
            }
        }
    }
    for (const auto& layer : line.glow) {
        const bool before = layer.visible(false), after = layer.visible(true);
        const auto usesStaticGlow = [&](const State& state) {
            return state.transform.opacity > 0.f
                && !((movingGlow || rubyGeometryPhase || shapeTransition) && state.transform.transformed)
                && ((before && state.phase != Phase::After) || (after && state.phase != Phase::Before));
        };
        // Record the source draws first: an unchanged frame reuses the blurred passes.
        std::vector<GlowDraw> draws;
        bool posedDraw = !scrambled.empty();
        inPhaseOrder([&](std::size_t index, Phase phase) {
            if (!usesStaticGlow(states[index])) return;
            posedDraw |= states[index].animatedInk.has_value();
            const float opacity = glowOpacity(states[index].transform.opacity * titleOpacity);
            const bool sample = rubyUtopiaEntry && opacity < .125f;
            if (phase == Phase::Wiping) {
                const float edge = utopia && !line.vertical ? transformedEdge(index) : states[index].edge;
                draws.push_back({index, false, edge, opacity, line.vertical, line.wipeRightToLeft, sample});
                draws.push_back({index, true, edge, opacity, line.vertical, line.wipeRightToLeft, sample});
            } else {
                draws.push_back({index, phase == Phase::After, std::nullopt, opacity, false, false, sample});
            }
        });
        const bool canonicalComposite = canonicalFadeGlow || canonicalUtopiaGlow || reverseSingingGlow;
        const bool bytePasses = particleEntryGlow || rubyUtopiaEntry;
        std::optional<GlowCompositeKey> key;
        if (!draws.empty() && !posedDraw && !canonicalComposite && !bytePasses && !compositingSpin && !layered
            && PreparedGlow::cacheable(canvas))
            key = GlowCompositeKey{draws, canvas.getTotalMatrix(), canvas.getDeviceClipBounds(),
                                   canvas.getLocalClipBounds(), line.bodyGlowTransitionBounds};
        const bool cached = key && layer.compositeCached(canvas, *key);
        auto glowBounds = line.bodyGlowTransitionBounds;
        if (!posedGlowInk.isEmpty()) {
            // One source carries the moving character and the resting neighbors.
            glowBounds.join(layer.sourceBounds());
            glowBounds.join(posedGlowInk);
        }
        const auto source = !cached && !draws.empty()
            ? layer.createSource(canvas, glowBounds, canonicalFadeGlow) : PreparedGlow::Source{};
        if (source.surface) {
            auto& glowCanvas = *source.surface->getCanvas();
            for (const auto& draw : draws) {
                const auto& ink = states[draw.index].animatedInk;
                const auto* path = ink ? &*ink : draw.index >= firstSymbol ? &paintCells[draw.index].path : nullptr;
                layer.drawCell(glowCanvas, draw.index, draw.after, draw.edge, path, draw.opacity,
                               draw.vertical, draw.reverse, draw.sampleCoverage);
            }
            if (canonicalComposite) layer.compositeCanonical(canvas, source);
            else if (key) layer.compositeCapturing(canvas, source, std::move(*key));
            else layer.composite(canvas, source, bytePasses, compositingSpin);
        }
        if (movingGlow)
            inPhaseOrder([&](std::size_t index, Phase phase) {
                const auto& state = states[index];
                if (!state.transform.transformed) return;
                const auto draw = [&](bool afterPhase, std::optional<float> edge) {
                    layer.compositeTransformedCell(canvas, index, afterPhase, edge,
                                                   state.transform.matrix, state.transform.opacity);
                };
                if (phase == Phase::Wiping) {
                    draw(after, state.edge);
                } else {
                    draw(phase == Phase::After, std::nullopt);
                }
            });
    }
    std::optional<SkAutoCanvasRestore> pulseLayer;
    if (line.scanline.energyPulse && !line.bodyInk.isEmpty() && std::ranges::any_of(line.cells,
        [&](const auto& cell) { return line.scanline.sweeping(cell, tMs); })) {
        if (const auto front = line.scanline.frontAt(line.cells, tMs, line.inkStart, false)) {
            // 只让当前正文锋面鼓起。上方注音保留自己的高亮与位置，换字间隙不残留波峰。
            pulseLayer.emplace(&canvas, false);
            SkPaint paint;
            paint.setImageFilter(energyPulseFilter(*front, line.scanline.halfWidth, line.bodyInk, line.vertical));
            canvas.saveLayer(nullptr, &paint);
        }
    }
    const auto drawGlyphPaint = [&] {
        if (line.hasOuterOutline)
            drawLayer(Layer::OuterOutline, line.images.outer, line.materials.outer,
                      {line.beforeOuterGradient, line.afterOuterGradient});
        if (line.hasOutline)
            drawLayer(Layer::Outline, line.images.outline, line.materials.outline,
                      {line.beforeOutlineGradient, line.afterOutlineGradient});
        drawLayer(Layer::Body, line.images.body, line.materials.body, {line.beforeGradient, line.afterGradient});
        if (characterFrame.entering() || hasRoleStars) paint.setColorFilter(nullptr);
    };
    if (boilFilter) {
        // 离屏层只产生正文外缘的一圈笔触。原字与扫色继续直接画到目标，避免二次栅格量化；
        // 同时开着其他滤镜时，这圈笔触与原字一起进入后面的滤镜链。
        PostFilterLayer boil(canvas, std::move(boilFilter));
        drawGlyphPaint();
        if (line.volumeSignal) drawVolume(VolumeSignal::Pass::Contour);
        boil.finish();
    }
    if (characterFrame.active()) {
        if (characterFrame.entering()) line.characterMotion->drawStar(canvas, characterFrame);
        for (std::size_t i = 0; i < states.size(); ++i)
            if (!states[i].rolePose) line.characterMotion->drawBehind(canvas, characterFrame, i, states[i].transform);
    }
    if (hasRoles && !historySample) {
        for (std::size_t i = 0; i < line.roleEffects.size(); ++i) {
            const auto& fx = line.roleEffects[i];
            if (!fx.characterMotion) continue;
            const auto frame = fx.characterMotion->at(tMs);
            if (!frame.active()) continue;
            if (int(i) == fx.runFirst && frame.entering()) fx.characterMotion->drawStar(canvas, frame);
            fx.characterMotion->drawBehind(canvas, frame, i - fx.runFirst, states[i].transform);
        }
    }
    const bool passToExit = line.characterMotion && line.characterMotion->takesGuide();
    if ((!characterFrame.active() || (characterFrame.leaving() && passToExit)) && line.scanline.shape.guidingStar()
        && !line.bodyInk.isEmpty() && !line.cells.empty()) {
        const auto& star = line.scanline.shape;
        const int start = wipeStart(line.cells.front()), end = wipeEnd(line.cells.back());
        const auto sample = [&](int time) -> std::optional<ScanlineShape::StarSample> {
            if (time < start || time < line.startMs) return std::nullopt;
            if (time >= end) {
                if (passToExit && time < line.characterMotion->exitStart())
                    return ScanlineShape::StarSample{line.characterMotion->guideRest(), 1.f, line.scanline.guideEndpoint(true)};
                return std::nullopt;
            }
            const float attack = line.characterMotion && line.characterMotion->handoff() ? 1.f : float(time - start) / 65.f;
            const float release = passToExit ? 1.f : float(end - time) / 95.f;
            const float alpha = std::clamp(std::min(attack, release), 0.f, 1.f);
            std::size_t restingCell = 0;
            for (std::size_t i = 0; i < line.cells.size(); ++i) {
                const auto& cell = line.cells[i];
                if (cell.path.isEmpty() || time < wipeStart(cell)) continue;
                restingCell = i;
                if (time >= wipeEnd(cell)) continue;
                const bool singing = usesUtopia(time, line.characterFade.side(time, line.startMs, line.endMs));
                const auto state = cellAt(i, time, singing, {});
                const float edge = animatedWipe(state, singing)
                    ? posedEdge(cell, state.transform, time, singing) : state.edge;
                const float cross = line.characterMotion ? line.characterMotion->guideEdge(line.starEdge, state.progress) : line.starEdge;
                return ScanlineShape::StarSample{star.starCenter(edge, cross, state.progress, line.vertical),
                                                 alpha * state.transform.opacity, line.scanline.guideColor(i)};
            }
            // Gaps and timed spaces share the flame's resting front, without a bounce.
            const auto edge = line.scanline.frontAt(line.cells, time, line.inkStart, false);
            if (!edge) return std::nullopt;
            return ScanlineShape::StarSample{star.starCenter(*edge, line.starEdge, 0.f, line.vertical), alpha,
                                             line.scanline.guideColor(restingCell)};
        };
        // Once the exit owns the head, let the guide's actual trail fade behind it.
        if (characterFrame.leaving())
            star.drawGuide(canvas, line.characterMotion->exitStart() - 1, line.vertical, line.wipeRightToLeft,
                           sample, characterFrame.exit / CharacterMotion::returnTrailSpan);
        else
            star.drawGuide(canvas, tMs, line.vertical, line.wipeRightToLeft, sample);
    }
    drawGlyphPaint();
    // The GPU repaints the sweeping cells after the body.
    const float scanlineAlpha = line.scanline.alphaAt(tMs);
    const auto scanlineShader = [&](const auto& cell, const State& state, int layer, bool after) -> sk_sp<SkShader> {
        // Follow the active paint of this role/glyph, including its gradient domain.
        // The solid color stored beside a gradient is an inactive editor value.
        if (cell.bodyPaintIndex < 0 || line.scanline.paint.mode == ScanlineColorMode::Color)
            return line.scanline.gradients[layer][after];
        const auto& paint = line.roleBodyPaints[cell.bodyPaintIndex];
        // A posed glyph path carries its own glyph-space gradient; a canvas-posed one already does.
        return poseGlyphShader(paint.scanlineGradients[layer][after], paint.glyphScanline[layer][after],
                               state.animatedInk ? &state.transform.matrix : nullptr);
    };
    if (utopia || movingRoleFront) {
        line.scanline.drawPosed(canvas, line.cells, tMs, line.inkStart,
            [&](std::size_t index) { return line.vertical ? states[index].edge : transformedEdge(index); },
            [&](std::size_t index) { return states[index].transform.opacity * scanlineAlpha; },
            [&](SkCanvas& target, std::size_t index, int layer, bool after, float slice) {
                const auto& cell = paintCells[index];
                const auto& state = states[index];
                // Band alpha, blend mode and the cell's opacity apply to the composed stack.
                const float opacity = slice;
                const auto& stroke = layer == 0 ? cell.outerOutline : cell.outline;
                if (opacity <= 0 || (layer < 2 && (!stroke || stroke->phaseWidth(after) <= 0))) return;
                SkAutoCanvasRestore keep(&target, true);
                if (layer < 2 && stroke->protectBody) {
                    target.clipPath(cell.path, SkClipOp::kDifference, true);
                    if (layer == 0 && cell.outline) target.clipPath(cell.outline->phasePath(after), SkClipOp::kDifference, true);
                }
                const auto shader = scanlineShader(cell, state, layer, after);
                paint.setMaskFilter(layer < 2 ? stroke->blur[after] : nullptr);
                paint.setShader(shader);
                paint.setColor(shader ? SK_ColorWHITE
                    : layer < 2 ? line.scanline.paint.shade(stroke->before, stroke->after, after)
                                : line.scanline.paint.shade(cell.before, cell.after, after));
                paint.setAlphaf(paint.getAlphaf() * opacity);
                // The same posed outline as the body pass: fixed width around the posed glyph.
                if (state.animatedInk) {
                    if (layer < 2) drawFixedOutline(target, *state.animatedInk, paint, stroke->phaseWidth(after));
                    else drawPosedGlyphPath(target, *state.animatedInk, paint);
                    paint.setBlender(nullptr);
                    return;
                }
                if (state.transform.transformed) {
                    target.concat(state.transform.matrix);
                    drawPosedGlyphPath(target, layer < 2 ? stroke->phasePath(after) : cell.path, paint);
                } else target.drawPath(layer < 2 ? stroke->phasePath(after) : cell.path, paint);
                paint.setBlender(nullptr);
            });
    } else line.scanline.draw(canvas, line.cells, tMs, line.inkStart, line.inkTop,
                              [&](SkCanvas& target, std::size_t index, bool sung) {
        const auto& cell = paintCells[index];
        const auto& state = states[index];
        const float opacity = state.transform.opacity * scanlineAlpha;
        if (opacity <= 0) return;
        // A fading cell composes its outline/body stack before its opacity applies.
        const int restoreTo = target.getSaveCount();
        if (opacity < 1.f) target.saveLayerAlphaf(nullptr, opacity);
        if (state.transform.transformed) {
            const float pad = line.scanline.solidPad;
            // The line-wide scanline mask stays within the unposed ink band.
            target.clipRect(SkRect::MakeLTRB(-1e6f, line.bodyInk.top() - pad, 1e6f, line.bodyInk.bottom() + pad),
                            SkClipOp::kIntersect, true);
            if (!state.animatedInk) target.concat(state.transform.matrix);
        }
        const auto& body = state.animatedInk ? *state.animatedInk : cell.path;
        const auto setPaint = [&](int layer, std::uint32_t before, std::uint32_t after) {
            const auto shader = scanlineShader(cell, state, layer, sung);
            paint.setShader(shader);
            paint.setColor(shader ? SK_ColorWHITE : line.scanline.paint.shade(before, after, sung));
        };
        for (const bool outer : {true, false}) {
            const auto& stroke = outer ? cell.outerOutline : cell.outline;
            if (!stroke || stroke->phaseWidth(sung) <= 0) continue;
            SkAutoCanvasRestore keep(&target, true);
            if (stroke->protectBody) {
                target.clipPath(body, SkClipOp::kDifference, true);
                if (outer && cell.outline) {
                    const auto inner = state.animatedInk ? cell.outline->phasePath(sung).makeTransform(state.transform.matrix)
                                                         : cell.outline->phasePath(sung);
                    target.clipPath(inner, SkClipOp::kDifference, true);
                }
            }
            paint.setMaskFilter(stroke->blur[sung]);
            setPaint(outer ? 0 : 1, stroke->before, stroke->after);
            if (!state.animatedInk) target.drawPath(stroke->phasePath(sung), paint);
            else if (stroke->protectBody) target.drawPath(stroke->phasePath(sung).makeTransform(state.transform.matrix), paint);
            else drawFixedOutline(target, body, paint, stroke->phaseWidth(sung));
        }
        paint.setMaskFilter(nullptr);
        setPaint(2, cell.before, cell.after);
        if (state.transform.transformed) drawPosedGlyphPath(target, body, paint);
        else target.drawPath(body, paint);
        paint.setShader(nullptr);
        target.restoreToCount(restoreTo);
    });
    if (line.hasStrokeFlash)
        for (std::size_t index = 0; index < line.cells.size(); ++index) {
            const auto& cell = paintCells[index];
            const auto& ink = states[index].animatedInk;
            const float opacity = states[index].rolePose ? states[index].transform.opacity : 1.f;
            drawStrokeFlash(canvas, ink ? *ink : cell.path, tMs - cell.startMs, cell.strokeFlashWidth,
                            cell.strokeFlashStrength * opacity, cell.strokeFlashColor);
        }
    if (pulseLayer) pulseLayer->restore();
    for (const auto& group : line.rubyGroups) {
        if (auto role = readingRole(group)) {
            SkAutoCanvasRestore keep(&canvas, true);
            canvas.concat(*role);
            group.draw(canvas, tMs, {}, line.rubySingingOrigin, rubyOpacity(group), wipeViewportHeight);
            continue;
        }
        if (const auto owner = group.utopiaExitOwner(); owner && tMs > line.followingDone[*owner]) {
            group.drawUtopiaExit(canvas, tMs, line.followingDone[*owner], line.utopiaTransition,
                                 line.rubySingingOrigin, wipeViewportHeight);
            continue;
        }
        std::optional<SkPoint> ownerPivot;
        if (const auto owner = group.fadeOwner(); rubyGeometryPhase && owner) {
            const auto& pivot = line.cells[*owner].pivot;
            ownerPivot = {(pivot.layoutLeft + pivot.layoutRight) * .5f, pivot.centerY};
        }
        ReadingShift shift(canvas, readingShift(group));
        group.draw(canvas, tMs, rubyScale, line.rubySingingOrigin, rubyOpacity(group), wipeViewportHeight,
                   rubyPose(group), ownerPivot, rubyEntryScale(group));
    }
    // Post-filters include the lyrics, volume bars and guiding star so the star
    // keeps the same appearance when it takes over from the entry animation.
    // Front particles, flame and bubble scanlines, scanline images and signal lamps stay outside.
    const bool filtered = postFilterRestore || accumulate || historySample;
    const auto drawReadingScanlines = [&] {
        if (!line.scanline.rubyHighlight || !line.scanline.repaintsGlyphs()
            || !line.scanline.frontAt(line.cells, tMs, line.inkStart)) return;
        for (const auto& group : line.rubyGroups) {
            if (auto role = readingRole(group)) {
                const float opacity = rubyOpacity(group);
                if (opacity <= 0.f) continue;
                SkAutoCanvasRestore keep(&canvas, true);
                canvas.concat(*role);
                if (opacity < 1.f) canvas.saveLayerAlphaf(nullptr, opacity);
                group.drawScanline(canvas, line.scanline, tMs, {}, line.rubySingingOrigin);
                continue;
            }
            ReadingShift shift(canvas, readingShift(group));
            group.drawScanline(canvas, line.scanline, tMs, readingScale, line.rubySingingOrigin);
        }
    };
    const bool paintVolumeWithText = filtered || exitLayer.has_value();
    if (filtered) drawReadingScanlines();
    if (paintVolumeWithText && line.volumeSignal) drawVolume();
    if (exitLayer) exitLayer->finish();
    if (characterFrame.leaving()) line.characterMotion->drawExit(canvas, characterFrame);
    if (hasRoles && !historySample) {
        for (std::size_t i = 0; i < line.roleEffects.size(); ++i) {
            const auto& fx = line.roleEffects[i];
            if (!fx.characterMotion || int(i) != fx.runFirst) continue;
            const auto frame = fx.characterMotion->at(tMs);
            if (frame.leaving()) fx.characterMotion->drawExit(canvas, frame);
        }
    }
    if (filtered) {
        if (postFilterRestore) postFilterRestore->finish(&filterCache_, line.postFilters.rasterKey(pass, tMs));
        if (historySample) return;
        if (accumulation) {
            accumulation->restore();
            if (historyOutput)
                historyOutput->finish(&filterCache_, line.postFilters.rasterKey(Pass::HistoryOutput, tMs));
        }
    }
    if (filterClip) filterClip->restore();
    // The GPU's front particle layer covers the main text and readings.
    if (!line.particles.empty()) {
        SkAutoCanvasRestore keep(&canvas, false);
        if (particleExitFade && opacityTransition)
            canvas.saveLayer(SkCanvas::SaveLayerRec(nullptr, nullptr, SkCanvas::kF16ColorType));
        drawSingParticles(canvas, line.particles, tMs, true, line.vertical, sampledKind, quantizedKind);
    }
    if (!filtered) drawReadingScanlines();
    if (line.scanline.shape && !line.scanline.shape.guidingStar() && !line.bodyInk.isEmpty()) {
        if (auto front = line.scanline.frontAt(line.cells, tMs, line.inkStart, false)) {
            if (posedFront)
                front = line.vertical ? states[*posedFront].edge : transformedEdge(*posedFront);
            if (line.scanline.image)
                line.scanline.image->draw(canvas, tMs, *front, line.bodyInk.centerY(), scanlineAlpha);
            else
                line.scanline.shape.draw(canvas, tMs, *front, line.bodyInk, line.rubyInkTop);
        }
    }
    if (!paintVolumeWithText && line.volumeSignal) drawVolume();
    if (decoratedLamp) {
        // Decorated lamps have their own countdown and share only the line's entry pose.
        restore.restore();
        drawDecoratedLamp();
    } else if (line.shapeSignal) {
        drawSignal(signalPose, [&] { line.shapeSignal->draw(canvas, tMs, signalTransition, paintShift); });
    }
}
}
