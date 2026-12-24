#include "skia_scene_state.h"
#include "../../scene/skia_text_projection.h"
#include "resolved_input.h"
#include "resolved_visualizer.h"
#include "../render_backend.h"
#include <algorithm>
#include <cmath>
#include <map>

namespace krok::subtitle::native::scene {
namespace {
void verifyFonts(const QJsonArray& fonts, SkiaFontFileSnapshot* shared = nullptr) {
    SkiaFontFileSnapshot local;
    auto& snapshot = shared ? *shared : local;
    for (const auto& value : fonts) {
        const auto resource = value.toObject();
        const auto expected = resource.value("sha256").toString().toLatin1();
        if (!value.isObject() || expected.size() != 64 || resource.value("path").toString().isEmpty()
            || snapshot.read(resource.value("path").toString()).sha256 != expected)
            throw BackendError("Skia 字体内容与场景几何快照不符");
    }
}
using namespace ::subtitle::skia;
bool plain(const LineImageFills& images, const LineMaterialFills& materials) {
    for (int i = 0; i < 2; ++i)
        if (images.body[i] || images.outline[i] || images.outer[i]
            || materials.body[i] || materials.outline[i] || materials.outer[i]) return false;
    return true;
}
bool plain(const BodyPaint& paint) {
    if (!plain(paint.images, paint.materials)) return false;
    for (int i = 0; i < 2; ++i)
        if (paint.gradients[i] || paint.outlineGradients[i] || paint.outerGradients[i]) return false;
    return true;
}
using ColorMap = std::map<std::uint32_t, std::uint32_t>;
void recolor(std::uint32_t& color, const ColorMap& colors) {
    if (const auto found = colors.find(color); found != colors.end()) color = found->second;
}
void recolor(StaticShadow& shadow, const ColorMap& colors) {
    for (auto* state : {&shadow.before, &shadow.after}) {
        if (state->shader || state->image || state->material) throw BackendError("Skia colour update needs a full painted-shadow configuration");
        recolor(state->color, colors);
    }
}
void recolor(StaticGlow& glow, const ColorMap& colors) {
    if (glow.before.extendedColor || glow.after.extendedColor)
        throw BackendError("Skia linear glow update needs full configuration");
    recolor(glow.before.color, colors); recolor(glow.after.color, colors);
}
void recolor(ResolvedCell& cell, const ColorMap& colors) {
    if (cell.bitmap) throw BackendError("Skia bitmap update needs full configuration");
    if (cell.glowGradients[0] || cell.glowGradients[1])
        throw BackendError("Skia painted glow update needs full configuration");
    recolor(cell.before, colors); recolor(cell.after, colors);
    for (auto* outline : {&cell.outline, &cell.outerOutline})
        if (*outline) { recolor((*outline)->before, colors); recolor((*outline)->after, colors); }
}
void recolor(ResolvedSubtitleInput& input, const ColorMap& colors) {
    if (colors.empty()) return;
    if (input.lineBand.image) throw BackendError("Skia band colour update needs full configuration");
    for (auto& line : input.lines) {
        if (line.beforeGradient || line.afterGradient || line.beforeOutlineGradient || line.afterOutlineGradient
            || line.beforeOuterGradient || line.afterOuterGradient || !plain(line.images, line.materials)
            || line.scanline.enabled || line.shapeSignal || line.volumeSignal || !line.particles.empty())
            throw BackendError("Skia effect colour update needs full configuration");
        for (const auto& paint : line.roleBodyPaints)
            if (!plain(paint)) throw BackendError("Skia role paint update needs full configuration");
        for (auto& cell : line.cells) recolor(cell, colors);
        recolor(line.shadow, colors); recolor(line.glow, colors);
        for (auto& shadow : line.cellShadows) recolor(shadow, colors);
        for (auto& role : line.roleGlows) {
            for (int i = 0; i < 2; ++i) if (role.gradients[i] || role.images[i])
                throw BackendError("Skia role glow update needs full configuration");
            recolor(role.glow, colors);
        }
        for (auto& group : line.rubyGroups) {
            for (int i = 0; i < 2; ++i)
                if (group.fillGradients[i] || group.fillImages[i] || group.fillMaterials[i]
                    || group.outlineGradients[i] || group.outerOutlineGradients[i]
                    || group.outlineImages[i] || group.outerOutlineImages[i]
                    || group.outlineMaterials[i] || group.outerOutlineMaterials[i]
                    || group.glowImages[i])
                    throw BackendError("Skia reading paint update needs full configuration");
            for (const auto& paint : group.cellPaints)
                if (!plain(paint)) throw BackendError("Skia reading role paint update needs full configuration");
            for (auto& cell : group.cells) recolor(cell, colors);
            recolor(group.shadow, colors);
            for (auto& shadow : group.cellShadows) recolor(shadow, colors);
            if (group.glow) recolor(*group.glow, colors);
        }
    }
}
std::uint32_t color(const QJsonValue& value) {
    const auto number = value.toDouble(-1);
    if (!value.isDouble() || !std::isfinite(number) || number < 0 || number > 4294967295.0 || std::floor(number) != number)
        throw BackendError("Invalid Skia incremental colour");
    return std::uint32_t(number);
}
void animate(ResolvedSubtitleInput& input, const QJsonArray& animations) {
    if (animations.size() != qsizetype(input.lines.size())) throw BackendError("Skia update line count differs from geometry");
    for (qsizetype i = 0; i < animations.size(); ++i) {
        if (input.lines[std::size_t(i)].title) continue; // Changing a title prepares the whole scene again.
        const auto modes = animations[i].toArray();
        const auto entry = modes.size() == 2 ? modes[0].toString() : QString{};
        const auto exit = modes.size() == 2 ? modes[1].toString() : QString{};
        if ((entry != "none" && entry != "fade" && entry != "slide_in" && entry != "rise")
            || (exit != "none" && exit != "fade" && exit != "slide_out" && exit != "rise"))
            throw BackendError("Invalid Skia ordinary line update");
        auto& animation = input.lines[std::size_t(i)].animation;
        if ((entry == "none") != (animation.inMs == 0) || (exit == "none") != (animation.outMs == 0))
            throw BackendError("Skia incremental animation cannot change its display window");
        animation.inDx = entry == "slide_in" ? animation.slideDistance : 0;
        animation.inDy = entry == "rise" ? animation.riseDistance : 0;
        animation.outDx = exit == "slide_out" ? animation.slideDistance : 0;
        animation.outDy = exit == "rise" ? -animation.riseDistance : 0;
    }
}
}
SkiaSceneState::Candidate SkiaSceneState::prepare(const QJsonObject& request, SkiaResourceCache* resources) {
    Candidate result;
    result.id = request.value("skia_resource_id").toString();
    result.incremental = request.value("skia_update").toBool();
    if (result.incremental) {
        const auto found = std::find_if(bases_.begin(), bases_.end(), [&](const auto& base) { return base.id == result.id; });
        if (result.id.isEmpty() || found == bases_.end()) throw BackendError("Skia geometry resource no longer exists");
        auto input = std::make_shared<ResolvedSubtitleInput>(*found->input);
        result.fonts = found->fonts; result.metrics = found->metrics;
        if (request.contains("audio_visualizer")) { // Only the layer under the subtitles changed.
            // No glyph is shaped again, and Python has just checked the font files. Hashing them here as well
            // takes longer than everything else in this update together.
            SkiaFontFileSnapshot snapshot;
            input->visualizer = resolveAudioVisualizer(request.value("audio_visualizer"), snapshot);
            result.input = std::move(input);
            result.prepared = std::make_shared<const PreparedScene>(*result.input);
            return result;
        }
        verifyFonts(found->fonts);
        if (!request.value("colors").isArray() || !request.value("animations").isArray())
            throw BackendError("Skia incremental draw state is missing");
        ColorMap colors;
        const auto entries = request.value("colors").toArray();
        if (entries.size() > 4096) throw BackendError("Skia colour map is too large");
        for (const auto& value : entries) {
            const auto pair = value.toArray();
            if (pair.size() != 2) throw BackendError("Invalid Skia colour pair");
            const auto old = color(pair[0]), next = color(pair[1]);
            if ((old >> 24) != (next >> 24) || !colors.emplace(old, next).second)
                throw BackendError("Skia colour map changes opacity or has duplicate entries");
        }
        recolor(*input, colors);
        animate(*input, request.value("animations").toArray());
        result.input = std::move(input);
    } else {
        SkiaFontFileSnapshot snapshot;
        result.input = std::make_shared<const ResolvedSubtitleInput>(resolvedSkiaInput(request, resources, &snapshot));
        result.fonts = request.value("skia_resource_fonts").toArray();
        result.metrics = request.value("skia_layout").toObject().value("metrics_identity");
        if (!result.id.isEmpty()) {
            if (!request.value("skia_resource_fonts").isArray()) throw BackendError("Skia geometry font snapshot is missing");
            verifyFonts(result.fonts, &snapshot);
        }
    }
    result.prepared = std::make_shared<const ::subtitle::skia::PreparedScene>(*result.input);
    return result;
}
void SkiaSceneState::accept(const Candidate& candidate) {
    if (candidate.incremental || candidate.id.isEmpty()) return;
    std::erase_if(bases_, [&](const auto& base) { return base.id == candidate.id; });
    bases_.push_back({candidate.input, candidate.id, candidate.fonts, candidate.metrics});
    while (bases_.size() > 2) bases_.pop_front();
}
}
