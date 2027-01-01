#include "resolved_input.h"
#include "resolved_wipe.h"
#include "resolved_glyph.h"
#include "resolved_bitmap_guide.h"
#include "resolved_line_band.h"
#include "resolved_particles.h"
#include "resolved_ruby.h"
#include "resolved_role_paints.h"
#include "resolved_role_effects.h"
#include "resolved_signal.h"
#include "image_fill_cache.h"
#include "scene_input.h"
#include "vertical_text.h"
#include "../render_backend.h"
#include "../text_semantics.h"
#include "../../scene/skia_ir_projection.h"
#include "../../scene/skia_ir_contract.h"
#include "../../scene/skia_text_projection.h"
#include "../../protocol/json_value.h"
#include "include/core/SkPaint.h"
#include "include/core/SkMatrix.h"
#include <QtCore/QJsonArray>
#include <cmath>
#include <algorithm>
#include <string_view>

#include <QtGui/QImageReader>
#include <map>
namespace krok::subtitle::native {
namespace {
// 旧场景只记录风化退场的方向；缺少方向的入场沿画面向右，退场沿原书写轴。
::subtitle::skia::VisualExit resolveVisualTransition(const QJsonValue& value, float fontPx,
                                                     bool entering, int singingBoundaryMs,
                                                     ::subtitle::skia::ResolvedLine& line) {
    ::subtitle::skia::VisualExit effect;
    effect.fontPx = fontPx;
    if (value.isUndefined()) return effect;
    const auto spec = value.toObject();
    const auto kind = spec.value("kind").toString();
    const auto id = kind.toStdString();
    effect.kind = ::subtitle::skia::VisualExit::fromId(id);
    const bool character = entering ? id == "star_drop" : id == "candle_out" || id == "star_return";
    if (!character && effect.kind == ::subtitle::skia::VisualExitKind::None)
        protocol::rejectUnknownValue(kind, "入退场动画");
    const auto duration = spec.value("duration_ms").toDouble(-1.);
    if (!std::isfinite(duration)
        || duration < 0 || duration > 172800000 || duration != std::floor(duration))
        throw BackendError("Skia 字幕视觉动画类型或时长无效");
    if (character) {
        if (spec.value("band_only").toBool()) {
            auto& timing = line.lineBandTransition.character;
            if (entering) timing.entryMs = int(duration);
            else {
                timing.exitMs = int(duration);
                timing.starReturn = id == "star_return";
            }
            return {};
        }
        auto& motion = line.characterMotion;
        if (entering) {
            motion.entry = id;
            motion.entryMs = int(duration);
        } else {
            motion.exit = id;
            motion.exitMs = int(duration);
        }
        return {};
    }
    effect.durationMs = int(duration);
    effect.singingBoundaryMs = singingBoundaryMs;
    using ::subtitle::skia::VisualExitKind;
    using ::subtitle::skia::VisualSweepDirection;
    if (effect.kind == VisualExitKind::Wind || effect.kind == VisualExitKind::Burn) {
        const auto direction = spec.value("direction").toString(entering ? QStringLiteral("right") : QStringLiteral("writing"));
        if (direction == "left") effect.direction = VisualSweepDirection::Left;
        else if (direction == "right") effect.direction = VisualSweepDirection::Right;
        else if (direction == "up") effect.direction = VisualSweepDirection::Up;
        else if (direction == "down") effect.direction = VisualSweepDirection::Down;
        else if (direction != "writing") throw BackendError("Skia 风化或燃烧动画方向无效");
    }
    return effect;
}

std::uint32_t argb(const RgbaColor& c) {
    return (std::uint32_t(c.alpha) << 24) | (std::uint32_t(c.red) << 16) | (std::uint32_t(c.green) << 8) | c.blue;
}

// Reuse the body paint resolved for the active role, including its gradient
// domain. A borrowed role keeps its own fill across the entire line.
void prepareShapeColors(::subtitle::skia::ResolvedLine& line, const TextLine& source, const TextStyle& style,
                        const sk_sp<SkShader>& roleShader, float pad, const SkRect& canvasBounds,
                        SkiaImageFillCache& imageCache) {
    auto& band = line.scanline;
    if (!band.shape) return;
    const auto& mode = style.scanlineShapeColorMode;
    const bool inherit = mode == "inherit";
    const bool follow = mode == "follow_before" || mode == "follow_after";
    const auto& paint = band.paint;
    const PaintStyle* borrowed = nullptr;
    if (inherit) {
        // Keep the original shape palettes, including automatic guide-star colour changes.
        if (!band.shape.guidingStar()) return;
        if (style.scanlineMode == "role" && isGradientMode(style.scanlineRolePaint.mode))
            borrowed = &style.scanlineRolePaint;
        else if (paint.mode == ::subtitle::skia::ScanlineColorMode::Color) return;
    } else if (mode == "role") {
        borrowed = &style.scanlineShapePaint;
    } else if (!follow) return;

    auto borrowedShader = roleShader;
    if (!inherit && borrowed) {
        if (borrowed->mode == "image")
            borrowedShader = imageCache.fill(*borrowed, 1.f).shaderAt(SkMatrix::I());
        else if (isGradientMode(borrowed->mode)) {
            SkRect ink = SkRect::MakeEmpty();
            for (const auto& cell : line.cells) ink.join(cell.path.computeTightBounds());
            if (!ink.isEmpty())
                borrowedShader = ::subtitle::skia::lineGradient(*borrowed, ink, pad, canvasBounds);
        } else return;  // Solid roles already set the shape palette.
    }
    auto& colors = band.guideColors;
    colors.reserve(line.cells.size());
    const auto roleAt = [&](std::size_t index) {
        // The prepared cells are already reversed, the source style indices are not.
        return source.chars[source.wipeReverse ? source.chars.size() - 1 - index : index].styleIndex;
    };
    const auto sample = [&](::subtitle::skia::ScanlineShape::GuideColorAverage& average, const auto& cell) {
        const auto ink = cell.path.computeTightBounds();
        if (ink.isEmpty()) return;
        const auto* role = cell.bodyPaintIndex < 0 ? nullptr : &line.roleBodyPaints.at(cell.bodyPaintIndex);
        const auto shader = [&](bool sung) -> sk_sp<SkShader> {
            if (borrowed) {
                if (borrowed->gradientSpace == "glyph" && isGradientMode(borrowed->mode))
                    return ::subtitle::skia::lineGradient(*borrowed, ink, pad, canvasBounds);
                return borrowedShader;
            }
            if (follow) {
                const bool after = mode == "follow_after";
                const auto& image = (role ? role->images : line.images).body[after];
                if (image) return image.shaderAt(SkMatrix::I());
                return role ? role->gradients[after] : (after ? line.afterGradient : line.beforeGradient);
            }
            const auto& image = (role ? role->images : line.images).body[paint.sourceAfter(sung)];
            if (image) return image.shaderAt(SkMatrix::I());
            return (role ? role->scanlineGradients : band.gradients)[2][sung];
        };
        const auto brush = [&](bool sung) {
            SkPaint fill;
            fill.setShader(shader(sung));
            if (!fill.getShader()) {
                if (follow) fill.setColor(mode == "follow_after" ? cell.after : cell.before);
                else if (borrowed && !inherit) fill.setColor(argb(borrowed->color));
                else fill.setColor(paint.shade(cell.before, cell.after, sung));
            }
            return fill;
        };
        average.addGlyph(ink, line.vertical, brush(true), inherit && paint.splitAtFront() ? std::optional{brush(false)} : std::nullopt);
    };
    for (std::size_t first = 0; first < line.cells.size();) {
        std::size_t last = first + 1;
        while (last < line.cells.size() && (borrowed || roleAt(last) == roleAt(first))) ++last;
        ::subtitle::skia::ScanlineShape::GuideColorAverage average;
        for (auto i = first; i < last; ++i) sample(average, line.cells[i]);
        // Hold through a blank run. Leading blanks inherit the first visible color.
        if (const auto color = average.color()) colors.resize(last, *color);
        else if (!colors.empty()) colors.resize(last, colors.back());
        first = last;
    }
}

void applyVerticalGeometry(::subtitle::skia::ResolvedCell& glyph, const QJsonObject& cell,
                           const std::wstring& text, double version, bool japaneseGlyphs,
                           bool textCells, bool vectorGuide, double dpr, const ResolvedGlyphContext& glyphs) {
    const auto code = text.size() == 1 ? text.front() : L'\0';
    const bool rotated = verticalRotates(text);
    const bool shifted = verticalShiftedScalar(code);
    const bool upright = verticalUprightScalar(code);
    const bool extended = text.empty() || code == L' ' || code == 0x3000
        || (code >= L'0' && code <= L'9') || (code >= L'A' && code <= L'Z') || (code >= L'a' && code <= L'z')
        || (code >= 0x00c0 && code <= 0x00d6) || (code >= 0x00d8 && code <= 0x00f6) || (code >= 0x00f8 && code <= 0x00ff);
    const bool baseGlyph = (verticalRotatedScalar(code) || shifted) ? japaneseGlyphs
        : (upright || (version == 2 && extended));
    if (!vectorGuide && !glyph.bitmap && !baseGlyph && !textCells)
        throw BackendError("Skia 竖排单元包含未验证字符或缺少日文字形能力");
    if (rotated != cell.contains("rotation_pivot_x"))
        throw BackendError("Skia 竖排单元的字形旋转与源字符不符");

    const auto top = cell.value("wipe_top"), bottom = cell.value("wipe_bottom");
    if (!top.isDouble() || !bottom.isDouble() || !std::isfinite(top.toDouble()) || !std::isfinite(bottom.toDouble())
        || bottom.toDouble() <= top.toDouble() || std::abs(top.toDouble()) > 1e6 || std::abs(bottom.toDouble()) > 1e6)
        throw BackendError("Skia 竖排单元框无效");
    glyph.top = float(top.toDouble() * dpr);
    glyph.bottom = float(bottom.toDouble() * dpr);
    if (glyph.bitmap && (std::abs(glyph.top - glyph.bitmap->box.top()) > 1e-3
                         || std::abs(glyph.bottom - glyph.bitmap->box.bottom()) > 1e-3))
        throw BackendError("Skia 竖排图片导唱符的走字范围与图片框不一致");
    if (vectorGuide && !glyph.path.isEmpty()
        && std::abs(glyph.path.computeTightBounds().centerY() - (glyph.top + glyph.bottom) * .5f) > 1e-3)
        throw BackendError("Skia 竖排矢量导唱符未居中于单元框");
    if (rotated) {
        const auto pivot = cell.value("rotation_pivot_x");
        if (!pivot.isDouble() || !std::isfinite(pivot.toDouble()) || std::abs(pivot.toDouble()) > 1e6)
            throw BackendError("Skia 竖排旋转轴无效");
        glyph.path = glyphs.transform(glyph.path, SkMatrix::RotateDeg(
            90.f, {float(pivot.toDouble() * dpr), (glyph.top + glyph.bottom) * 0.5f}));
    }
}
// Glass materials need the blurred outline of the glyphs they cover. Each line
// and each ruby group gets one height map, shared by all of its glass paints.
static void attachGlassShapes(::subtitle::skia::ResolvedLine& line) {
    using ::subtitle::skia::MaterialPaint;
    const auto attach = [](const std::vector<::subtitle::skia::ResolvedCell>& cells,
                           std::vector<MaterialPaint*> materials) {
        std::erase_if(materials, [](const MaterialPaint* m) { return !m->usesShape(); });
        if (materials.empty()) return;
        std::vector<const SkPath*> paths;
        paths.reserve(cells.size());
        for (const auto& cell : cells) paths.push_back(&cell.path);
        const auto shape = ::subtitle::skia::makeGlassShape(paths);
        for (auto* material : materials) material->glass = shape;
    };
    const auto collect = [](::subtitle::skia::LineMaterialFills& fills, std::vector<MaterialPaint*>& out) {
        for (auto* group : {&fills.body, &fills.outline, &fills.outer})
            for (auto& material : *group) out.push_back(&material);
    };
    const auto collectShadows = [](auto& owner, std::vector<MaterialPaint*>& out) {
        const auto collect = [&](auto& shadow) {
            out.push_back(&shadow.before.material);
            out.push_back(&shadow.after.material);
        };
        collect(owner.shadow);
        for (auto& shadow : owner.cellShadows) collect(shadow);
    };
    std::vector<MaterialPaint*> lineMaterials;
    collectShadows(line, lineMaterials);
    collect(line.materials, lineMaterials);
    for (auto& paint : line.roleBodyPaints) collect(paint.materials, lineMaterials);
    attach(line.cells, std::move(lineMaterials));
    for (auto& group : line.rubyGroups) {
        std::vector<MaterialPaint*> groupMaterials;
        for (auto* phases : {&group.fillMaterials, &group.outlineMaterials, &group.outerOutlineMaterials})
            for (auto& material : *phases) groupMaterials.push_back(&material);
        for (auto& paint : group.cellPaints) collect(paint.materials, groupMaterials);
        collectShadows(group, groupMaterials);
        attach(group.cells, std::move(groupMaterials));
    }
}
// The GPU paints an image it cannot decode in the paint's own colour. Glow and
// shadow paints carry no body protection, so they become plain solid paints.
void solidUndecodableDecorationImages(RenderScene& scene) {
    std::map<std::wstring, bool> readable;
    const auto fix = [&](PaintStyle& paint) {
        if (paint.mode != "image") return;
        const auto [found, inserted] = readable.try_emplace(paint.imagePath, false);
        if (inserted)
            found->second = !paint.imagePath.empty()
                && QImageReader(QString::fromStdWString(paint.imagePath)).canRead();
        if (!found->second) paint.mode = "solid";
    };
    const auto fixStyle = [&](TextStyle& style) {
        for (auto* paint : {&style.beforeDecorPaint, &style.afterDecorPaint,
                            &style.rubyBeforeDecorPaint, &style.rubyAfterDecorPaint,
                            &style.beforeGlowPaint, &style.afterGlowPaint,
                            &style.rubyBeforeGlowPaint, &style.rubyAfterGlowPaint})
            fix(*paint);
    };
    fixStyle(scene.style);
    for (auto& style : scene.lineStyles) fixStyle(style);
    for (auto& style : scene.charStyles) fixStyle(style);
}
}
::subtitle::skia::ResolvedSubtitleInput resolvedSkiaSource(
    const QJsonObject& ir, SkiaImageFillCache& imageCache, const ::subtitle::skia::LineBandTexture* sharedBand,
    bool staticTitle, scene::SkiaResourceCache* resourcesCache, scene::SkiaFontFileSnapshot* fontFiles) {
    auto projected = scene::skiaSceneFromIr(ir, staticTitle);
    solidUndecodableDecorationImages(projected);
    solidUndecodableDecorationImages(projected);
    const auto features = ir.value("required_features").toArray();
    const int outlineLayers = features.contains("p06_secondary_solid_outline") ? 2
        : features.contains("p06_primary_solid_outline") ? 1 : 0;
    const bool roleBodyPaints = features.contains("p06_role_body_paints");
    const bool roleStaticGlow = features.contains("p06_role_static_glow");
    const bool roleStaticShadow = features.contains("p06_role_static_shadow");
    const bool roleShadowPaints = features.contains("p06_role_shadow_paints");
    const bool roleVectorGuides = features.contains("p05_role_vector_guides");
    const bool gradientGlowWithoutTexturedRoles = features.contains("p06_gradient_glow");
    const auto glowPaints = (gradientGlowWithoutTexturedRoles || features.contains("p06_role_gradient_glow"))
        ? GlowPaintSupport::LineGradients
        : features.contains("p06_vertical_gradient_glow") ? GlowPaintSupport::VerticalGradient : GlowPaintSupport::Solid;
    const bool gradientGlow = glowPaints != GlowPaintSupport::Solid;
    const bool latinPrimaryOutline = features.contains("p06_latin_primary_outline");
    const bool latinSecondaryOutline = features.contains("p06_latin_secondary_outline");
    const bool bodyGradients = features.contains("p06_body_gradient") || roleBodyPaints;
    const bool roleOutlineGradients = features.contains("p06_role_outline_gradient");
    const bool roleOutlinePaints = features.contains("p06_role_outline_paints");
    const bool outlineGradients = features.contains("p06_outline_gradient") || roleOutlineGradients || roleOutlinePaints;
    const bool inlineAvatars = features.contains("p08_inline_bitmap_guides");
    const bool imageFills = features.contains("p06_image_fill") || roleBodyPaints;
    const bool bodyShadowGradients = features.contains("p06_body_gradient_shadow");
    const bool bodyShadowImages = features.contains("p06_body_image_shadow");
    // Validation only: every paint, decoration and signal kind is implemented.
    validateSkiaScene(projected, true, {.outlineLayers = 2, .bodyGradients = true,
        .outlineGradients = true, .imageFills = true, .staticShadow = true, .staticGlow = true,
        .customShapeSignal = true, .imageShapeSignal = true, .decoratedShapeSignal = true,
        .vectorShapeSignal = true, .volumeSignal = true, .staticLineBand = true,
        .roleOutlines = true, .roleBodyPaints = true, .roleStaticShadow = true, .roleStaticGlow = true,
        .bodyShadowGradients = true, .bodyShadowImages = true, .roleShadowPaints = true,
        .glowPaints = GlowPaintSupport::LineGradients});
    const bool staticGlow = features.contains("p06_static_glow");
    if ((latinPrimaryOutline || latinSecondaryOutline) && (roleBodyPaints || roleStaticGlow || staticGlow))
        splitLatinOutlineStyles(projected, latinPrimaryOutline, latinSecondaryOutline);
    const auto layout = ir.value("skia_layout").toObject();
    const auto transformVersion = layout.value("character_transform_schema").toDouble();
    const bool allowTransformedWipe = transformVersion >= 2;
    const auto verticalVersion = layout.value("vertical_solid_schema").toDouble(-1);
    const bool japaneseGlyphs = ir.value("required_features").toArray().contains("p05_vertical_japanese_glyphs");
    const bool verticalTextCells = features.contains("p05_vertical_text_cells");
    if (layout.value("version").toInt() != 2 || layout.value("metrics_identity").toString().size() != 64
        || !layout.value("fonts").isObject() || !layout.value("lines").isArray()
        || !layout.value("runs").isArray())
        throw BackendError("Skia 缺少版本化的最终布局与度量快照");
    const auto lines = layout.value("lines").toArray();
    const auto resources = lines.isEmpty() && layout.value("fonts").toObject().isEmpty()
        ? scene::FontResourceTable{} : scene::loadSkiaFontResources(layout.value("fonts").toObject(), fontFiles);
    const auto originalTrack = ir.value("track").toObject();
    const auto originalLines = originalTrack.value("lines").toArray();
    if (lines.size() != int(projected.lines.size()) || lines.size() > 4096)
        throw BackendError("Skia 最终布局行数不一致或超限");
    const auto runs = layout.value("runs").toArray();
    if (runs.size() > 4096) throw BackendError("Skia 字体实例数量超限");
    ResolvedGlyphContext glyphs;
    glyphs.resources = resourcesCache;
    for (const auto& value : runs) {
        if (!value.isObject()) throw BackendError("Skia 字体实例必须为对象");
        const auto run = value.toObject();
        if (run.value("rtl").toBool()) throw BackendError("Skia 当前规范布局尚不支持 RTL");
        glyphs.fonts.push_back(scene::skiaRunFonts(run, resources, resourcesCache));
        glyphs.mixedFallback.push_back(run.value("mixed_fallback").toBool());
        glyphs.allowNotdefFallback.push_back(run.value("allow_notdef_fallback").toBool());
        glyphs.languages.push_back(run.value("language").toString("und").toStdString());
    }
    glyphs.dpr = ir.value("screen").toObject().value("dpr").toDouble(1);
    const auto particleSprites = resolveSkiaParticleSprites(projected);
    ::subtitle::skia::ResolvedSubtitleInput out{projected.width, projected.height, {}};
    out.viewport = skiaViewport(projected);
    if (projected.lineBand.enabled) {
        out.lineBand = sharedBand ? *sharedBand : resolveLineBandTexture(projected.lineBand, imageCache,
            features.contains("p08_animated_staff_line_band") || features.contains("p08_animated_line_band")
                || features.contains("p08_line_band_image_sequence"));
        out.lineBand.waterEcho = features.contains("p08_water_echo_line_band");
    }
    std::size_t totalCells = 0, totalPoints = 0, totalGroups = 0;
    for (int index = 0; index < lines.size(); ++index) {
        const auto source = lines[index].toObject();
        const auto& line = projected.lines[index];
        const auto& style = projected.lineStyles[index];
        const bool fadedUtopiaScanline = usesFadedUtopiaScanline(line, style);
        const bool fixedFadedScanline = fadedUtopiaScanline && (style.scanlineMode == "default" || style.scanlineMode == "color");
        const bool roleFadedScanline = fixedFadedScanline && line.bursts.empty()
            && features.contains("p07_inline_role_faded_scanline");
        const bool ordinaryLineAnimation = (line.entryAnimation == "none" || line.entryAnimation == "fade"
                || line.entryAnimation == "slide_in" || line.entryAnimation == "rise")
            && (line.exitAnimation == "none" || line.exitAnimation == "fade" || line.exitAnimation == "slide_out"
                || line.exitAnimation == "rise");
        if (!source.value("cells").isArray()) throw BackendError("Skia 最终布局缺少单元");
        const auto cells = source.value("cells").toArray();
        const auto original = originalLines[index].toObject();
        const auto intervals = original.value("resolved_intervals").toArray();
        const auto sourceChars = original.value("chars").toArray();
        if (cells.size() != int(line.chars.size()) || intervals.size() != cells.size() || (totalCells += cells.size()) > 65536)
            throw BackendError("Skia 最终布局与解析计时单元不一致或超限");
        ::subtitle::skia::ResolvedLine prepared{{}, line.displayWindows[0].startMs, line.displayWindows[0].endMs};
        prepared.hidden = source.value("hidden").toBool(false);
        prepared.visualEntry = resolveVisualTransition(source.value("visual_entry"), style.fontSize, true,
                                                       line.startMs, prepared);
        prepared.visualExit = resolveVisualTransition(source.value("visual_exit"), style.fontSize, false,
                                                      line.endMs, prepared);
        const bool hasCharacterMotion = prepared.characterMotion.active();
        if (hasCharacterMotion || source.contains("role_effects")) {
            prepared.characterMotion.fontPx = style.fontSize;
            prepared.characterMotion.stacked = original.value("page_line_count").toInt() > 1;
            prepared.characterMotion.lowerLane = original.value("layout_lane").toInt(line.lane) > 0;
        }
        const bool scramble = prepared.visualEntry.kind == ::subtitle::skia::VisualExitKind::Scramble
            || prepared.visualExit.kind == ::subtitle::skia::VisualExitKind::Scramble;
        if (scramble) prepared.scramble.seed = std::uint32_t(index + 1) * 0x51ed270bu + std::uint32_t(line.startMs);
        if (projected.lineBand.enabled) {
            const auto rect = source.value("line_band_rect").toArray();
            if (rect.size() != 4 || std::ranges::any_of(rect, [](const auto& value) {
                    return !value.isDouble() || !std::isfinite(value.toDouble()) || std::abs(value.toDouble()) > 1e6;
                }))
                throw BackendError("Skia 行背景带缺少有效的目标矩形");
            const auto px = [&](int i) { return float(rect[i].toDouble() * glyphs.dpr); };
            prepared.lineBand = SkRect::MakeLTRB(px(0), px(1), px(2), px(3));
            if (features.contains("p08_line_band_transition")) {
                const auto duration = [](const std::string& kind, bool entry, int value) {
                    if (kind == "none" || kind == "fade" || kind == "rise"
                        || kind == (entry ? "slide_in" : "slide_out")) return 0;
                    return value > 0 ? value : 600;
                };
                prepared.lineBandTransition.inMs = duration(line.entryAnimation, true, line.entryDurationMs);
                prepared.lineBandTransition.outMs = duration(line.exitAnimation, false, line.exitDurationMs);
            }
        } else if (source.contains("line_band_rect")) {
            throw BackendError("Skia 行背景带缺少能力声明");
        }
        prepared.noWipe = line.karaokeAnimation == "no_wipe";
        const float slide = std::max(style.fontSize * .9f, 36.f) * (line.lane == 0 ? -1.f : 1.f);
        const float rise = std::max(style.fontSize * .35f, 18.f);
        using Kind = ::subtitle::skia::CharacterFade::Kind;
        const auto kindOf = [](const std::string& animation) {
            return animation == "char_drip" ? Kind::Drip : animation == "spin_flip" ? Kind::Spin : Kind::Fade;
        };
        const auto perCharacter = [](const std::string& animation) {
            return animation == "char_fade" || animation == "char_drip" || animation == "spin_flip";
        };
        const bool charEntry = perCharacter(line.entryAnimation), charExit = perCharacter(line.exitAnimation);
        const auto entryParticleKind = scene::skiaParticleKindForTransition(QString::fromStdString(line.entryAnimation), true);
        const auto exitParticleKind = scene::skiaParticleKindForTransition(QString::fromStdString(line.exitAnimation), false);
        const bool particleEntry = !entryParticleKind.isEmpty(), particleExit = !exitParticleKind.isEmpty();
        const bool geoEntry = particleEntry || line.entryAnimation == "tracking_in" || line.entryAnimation == "wave_in"
            || line.entryAnimation == "stretch_in" || line.entryAnimation == "glow_in"
            || line.entryAnimation == "random_zoom";
        const bool geoExit = particleExit || line.exitAnimation == "scatter_out" || line.exitAnimation == "converge_out"
            || line.exitAnimation == "stretch_out" || line.exitAnimation == "glow_out"
            || line.exitAnimation == "random_zoom";
        const bool noiseEntry = line.entryAnimation == "noise", noiseExit = line.exitAnimation == "noise";
        const bool singingScale = line.karaokeAnimation == "utopia";
        const bool utopiaEntry = line.entryAnimation == "utopia", utopiaExit = line.exitAnimation == "utopia";
        const bool utopia = singingScale || utopiaEntry || utopiaExit;
        const bool annotated = !source.value("ruby_groups").toArray().isEmpty();
        const bool hasInlineRoles = std::ranges::any_of(line.chars, [](const auto& cell) { return cell.styleIndex >= 0; });
        // Cell order does not change the per-cell singing pose on lines without readings.
        const bool vectorGuides = std::ranges::any_of(line.chars, [](const auto& cell) { return bool(cell.vectorGlyph); });
        // A bitmap guide's glow takes the line's glow paint on any line.
        const bool bitmapGradientGlow = features.contains("p08_bitmap_guide_gradient_glow") && !staticTitle;
        const bool reverseBitmapLine = line.wipeReverse && features.contains("p08_reverse_bitmap_guides")
            && !line.chars.empty()
            && std::ranges::all_of(line.chars, [](const auto& cell) { return cell.bitmapGuide && cell.bitmapGuide->noDecor; });
        const bool verticalSingingAnimation = style.vertical && singingScale && ordinaryLineAnimation
            && !line.wipeReverse && features.contains("p07_vertical_singing_line_animation")
            && (!line.scanlineEnabled || features.contains("p07_vertical_singing_scanline_line_animation"));
        const bool verticalScaledParticles = style.vertical && singingScale && !line.bursts.empty()
            && features.contains("p07_vertical_singing_with_particles");
        const bool verticalSinging = style.vertical && singingScale && features.contains("p07_vertical_singing_scale")
            && (!style.dualLineLayout || features.contains("p07_vertical_columns_singing_scale"))
            && (!line.zoomPulseEnabled || features.contains("p07_vertical_zoom_pulse"))
            && (!line.wipeReverse || (features.contains("p07_vertical_reverse_singing")
                && (!line.scanlineEnabled || features.contains("p07_vertical_reverse_scanline_singing")) && !annotated))
            && !style.rightToLeft && !vectorGuides && !hasInlineRoles
            && (verticalSingingAnimation || (line.entryAnimation == "none" && line.exitAnimation == "none"))
            && (!line.scanlineEnabled || features.contains("p07_vertical_scanline_singing"))
            && !line.strokeFlashEnabled && (line.bursts.empty() || verticalScaledParticles);
        const bool unscaledLineMotion = !style.vertical && !style.rightToLeft && !line.wipeReverse
            && (line.karaokeAnimation == "none" || prepared.noWipe) && ordinaryLineAnimation
            && (line.entryAnimation != "none" || line.exitAnimation != "none")
            && !line.zoomPulseEnabled && !line.strokeFlashEnabled && line.bursts.empty()
            && !hasInlineRoles;
        const auto matchesDecoration = [](const std::string& value, const char* kind) {
            return value == kind || value == "both";
        };
        const auto usesDecoration = [&](const char* kind) {
            return matchesDecoration(style.decorationKindForState(false), kind)
                || matchesDecoration(style.decorationKindForState(true), kind)
                || (annotated && (matchesDecoration(style.rubyDecorationKindForState(false), kind)
                                  || matchesDecoration(style.rubyDecorationKindForState(true), kind)));
        };
        const bool horizontalDecorationMotion = unscaledLineMotion && !line.scanlineEnabled
            && !features.contains("p05_lower_ruby");
        const bool horizontalGlowMotion = horizontalDecorationMotion && glowPaints == GlowPaintSupport::Solid
            && features.contains("p07_horizontal_glow_line_animation")
            && (!prepared.noWipe || features.contains("p07_no_wipe_decoration"))
            && usesDecoration("glow") && !usesDecoration("shadow");
        const bool noteExit = line.exitAnimation == "note" && features.contains("p07_ruby_petal_scanline_note_exit");
        const bool petalScanlineImage = noteExit && style.scanlineShape == "image"
            && features.contains("p07_ruby_petal_scanline_image");
        const bool petalScanline = line.scanlineEnabled && features.contains("p07_ruby_petal_entry_scanline")
            && line.entryAnimation == "petal" && (line.exitAnimation == "none" || noteExit) && singingScale
            && (style.scanlineShape == "band" || petalScanlineImage) && style.scanlineMode == "color";
        const bool petalNotePair = noteExit && petalScanline;
        // Readings transition with their owner cells on any horizontal forward line.
        const bool transformedRuby = annotated && !line.wipeReverse && !style.vertical;
        const bool rubyUtopiaExit = transformedRuby && utopiaExit
            && features.contains("p07_ruby_utopia_exit");
        const bool rubyUtopiaEntry = transformedRuby && utopiaEntry
            && features.contains("p07_ruby_utopia_entry");
        const bool spinEntry = line.entryAnimation == "spin_flip" && line.entryDurationMs > 0;
        const bool spinExit = line.exitAnimation == "spin_flip" && line.exitDurationMs > 0;
        const bool fadeEntry = features.contains("p07_character_entry_fade_composition")
            && line.entryAnimation == "char_fade";
        const bool fadeExit = features.contains("p07_ruby_character_exit_fade") && annotated
            && line.exitAnimation == "char_fade"
            && !matchesDecoration(style.rubyDecorationKindForState(false), "shadow")
            && !matchesDecoration(style.rubyDecorationKindForState(true), "shadow");
        const bool spinComposition = transformedRuby && (spinEntry || spinExit)
            && (!spinEntry || features.contains("p07_ruby_character_entry_spin"))
            && (!spinExit || features.contains("p07_ruby_character_exit_spin"));
        const bool dripEntry = line.entryAnimation == "char_drip" && line.entryDurationMs > 0;
        const bool dripExit = line.exitAnimation == "char_drip" && line.exitDurationMs > 0;
        const bool dripComposition = transformedRuby && features.contains("p07_ruby_character_drip")
            && (dripEntry || dripExit) && (!(dripEntry && dripExit) || features.contains("p07_ruby_character_drip_pair"));
        // Readings take each geometry phase of their owner whatever the other
        // phase, karaoke mode or particles do.
        const bool translationComposition = transformedRuby && features.contains("p07_ruby_character_translation")
            && (line.entryAnimation == "tracking_in" || line.entryAnimation == "wave_in")
            && line.entryDurationMs > 0;
        const bool affineExit = ((features.contains("p07_ruby_character_affine_exit")
                    && (line.exitAnimation == "scatter_out" || line.exitAnimation == "converge_out"
                        || line.exitAnimation == "random_zoom"))
                || (features.contains("p07_ruby_character_stretch_exit") && line.exitAnimation == "stretch_out"));
        const bool randomZoomEntry = features.contains("p07_ruby_character_affine_exit")
            && line.entryAnimation == "random_zoom" && line.entryDurationMs > 0;
        const bool waveScatter = features.contains("p07_ruby_character_wave_scatter")
            && line.entryAnimation == "wave_in" && line.exitAnimation == "scatter_out" && line.entryDurationMs > 0;
        const bool stretchEntry = features.contains("p07_ruby_character_stretch_entry")
            && line.entryAnimation == "stretch_in" && line.entryDurationMs > 0;
        const bool glowTransition = features.contains("p07_ruby_character_glow_transition")
            && ((line.entryAnimation == "glow_in" && line.entryDurationMs > 0)
                || (line.exitAnimation == "glow_out" && line.exitDurationMs > 0));
        const bool affineComposition = transformedRuby
            && ((line.exitDurationMs > 0 && (affineExit || waveScatter))
                || randomZoomEntry || stretchEntry || glowTransition);
        const bool pairedParticles = (features.contains("p07_ruby_energy_pair")
                || features.contains("p07_ruby_particle_assembly_pair")
                || features.contains("p07_ruby_particle_entry_exit")
                || features.contains("p07_ruby_mixed_particle_entry_exit") || petalNotePair)
            && line.entryDurationMs > 0 && line.exitDurationMs > 0;
        const bool particleComposition = transformedRuby && !line.bursts.empty()
            && ((line.entryDurationMs > 0 && line.exitAnimation == "none")
                || (line.exitDurationMs > 0 && line.entryAnimation == "none") || pairedParticles)
            && scene::allowsSkiaRubyParticleTransition(entryParticleKind, exitParticleKind, features);
        const bool symbolEntry = line.entryAnimation == "sparkle" || line.entryAnimation == "ripple"
            || line.entryAnimation == "note";
        const bool particleGlowAllowed = particleComposition
            && (line.exitAnimation == "none" || petalNotePair)
            && (petalNotePair || !features.contains("p07_ruby_petal_entry_flame_singing"))
            && (symbolEntry || line.entryAnimation == "heart" || scene::isSkiaFallingParticle(entryParticleKind));
        const bool particleEntryGlow = particleGlowAllowed && features.contains("p07_ruby_particle_entry_glow")
            && (!symbolEntry || features.contains("p07_ruby_symbol_entry_glow"))
            && (matchesDecoration(style.decorationKindForState(false), "glow")
                || matchesDecoration(style.decorationKindForState(true), "glow"));
        const bool geometryComposition = translationComposition || affineComposition || particleComposition;
        // Without readings the singing pose and per-character transition are independent layers.
        const bool fadeComposition = (fadeEntry || fadeExit)
            && (line.entryAnimation == "none" || fadeEntry
                || (fadeExit && (line.entryAnimation == "fade" || line.entryAnimation == "rise")))
            && (line.exitAnimation == "none" || fadeExit)
            && (line.karaokeAnimation == "none" || (singingScale && !line.zoomPulseEnabled))
            && !line.wipeReverse && !style.vertical && !style.rightToLeft
            && !line.scanlineEnabled && !line.strokeFlashEnabled && line.bursts.empty()
            && projected.charStyles.empty()
            && std::ranges::none_of(line.chars, [](const auto& cell) { return bool(cell.vectorGlyph); });
        const bool rubyParticles = annotated && layout.value("sing_twinkle_schema").toDouble(-1) >= 12;
        const bool rubyZoomLineAnimation = annotated && features.contains("p07_ruby_zoom_line_animation")
            && !style.vertical && !style.rightToLeft && !line.wipeReverse && !hasInlineRoles && !vectorGuides
            && !line.scanlineEnabled && !line.strokeFlashEnabled && line.bursts.empty();
        const bool lineAnimation = verticalSingingAnimation || (singingScale && (!line.zoomPulseEnabled || rubyZoomLineAnimation)
            && features.contains("p07_utopia_line_animation") && ordinaryLineAnimation);
        const bool roleSinging = features.contains("p07_role_singing_scale") && singingScale && !line.zoomPulseEnabled
            && ((line.entryAnimation == "none" && line.exitAnimation == "none" && !line.scanlineEnabled)
                || roleFadedScanline || ((inlineAvatars || roleVectorGuides)
                    && lineAnimation && !line.scanlineEnabled
                    && (line.entryAnimation == "none" || line.entryAnimation == "fade")
                    && (line.exitAnimation == "none" || line.exitAnimation == "fade")))
            && !line.strokeFlashEnabled && line.bursts.empty();
        prepared.singingScale = {singingScale, line.zoomPulseEnabled, style.zoomPulseCurveLevel, style.zoomPulsePeakPct};
        if (source.contains("pudding_sing_pct")) {
            const int strength = source.value("pudding_sing_pct").toInt(-1);
            if (strength < 1 || strength > 400) throw BackendError("Skia 布丁弹字强度超出范围");
            prepared.singingScale.puddingStrength = strength * .01f;
            if (source.contains("pudding_speed_pct")) {
                const int speed = source.value("pudding_speed_pct").toInt(-1);
                if (speed < 25 || speed > 400) throw BackendError("Skia 布丁弹字速度超出范围");
                prepared.singingScale.puddingSpeedPct = speed;
            }
        }
        if ((singingScale || ((rubyUtopiaEntry || rubyUtopiaExit) && source.contains("utopia_origin_x")))
            && annotated && !verticalSinging) {
            const auto origin = source.value("utopia_origin_x");
            if (!origin.isDouble() || !std::isfinite(origin.toDouble()) || std::abs(origin.toDouble()) > 1e6)
                throw BackendError("Skia Utopia 注音缺少有效的行原点");
            prepared.rubySingingOrigin = float(origin.toDouble() * glyphs.dpr);
        }
        prepared.utopiaTransition = {utopiaEntry, utopiaExit, style.tailMs, float(projected.height) / 15.f};
        prepared.noise = {noiseEntry ? line.entryDurationMs : 0, noiseExit ? line.exitDurationMs : 0,
                          line.endMs, style.fontSize};
        prepared.animation = {line.entryAnimation == "none" || charEntry || geoEntry || noiseEntry || utopiaEntry ? 0 : line.entryDurationMs,
                              line.exitAnimation == "none" || charExit || geoExit || noiseExit || utopiaExit ? 0 : line.exitDurationMs,
                              line.entryAnimation == "slide_in" ? slide : 0.f,
                              line.entryAnimation == "rise" ? rise : 0.f,
                              line.exitAnimation == "slide_out" ? slide : 0.f,
                              line.exitAnimation == "rise" ? -rise : 0.f,
                              horizontalGlowMotion};
        prepared.animation.puddingInMs = std::max(0, source.value("pudding_entry_ms").toInt());
        prepared.animation.puddingOutMs = std::max(0, source.value("pudding_exit_ms").toInt());
        prepared.animation.puddingEm = style.fontSize;
        prepared.animation.slideDistance = slide;
        prepared.animation.riseDistance = rise;
        const int delay = cells.size() > 1 ? 350 / (int(cells.size()) - 1) : 0;
        prepared.characterFade = {charEntry && line.entryDurationMs > 0, charExit && line.exitDurationMs > 0,
                                  line.endMs, delay, kindOf(line.entryAnimation), kindOf(line.exitAnimation)};
        prepared.characterGeometry = {geoEntry ? line.entryAnimation : "", geoExit ? line.exitAnimation : "",
                                      geoEntry ? line.entryDurationMs : 0, geoExit ? line.exitDurationMs : 0,
                                      line.endMs, style.fontSize};
        const bool geometry = prepared.characterGeometry.active();
        const bool customParticleTail = std::any_of(line.bursts.begin(), line.bursts.end(),
            [](const auto& burst) { return burst.lifeMinMs > 0; });
        prepared.particleVisibility = {particleEntry ? effects::fallEntryLeadMs(line.entryAnimation) : 0,
                                       (particleExit && exitParticleKind != "dissolve") || customParticleTail};
        prepared.rubyGeometryComposition = geometryComposition || (annotated && (geoEntry || geoExit));
        // Inside its window a geometry transition owns the cell pose, whatever else the line sings.
        prepared.geometryOwnsPose = geoEntry || geoExit;
        if (particleEntryGlow) {
            using Glow = ::subtitle::skia::ParticleEntryGlow;
            prepared.particleEntryGlow = symbolEntry ? Glow::SampledSymbols : Glow::Standard;
        }
        const bool transforms = prepared.characterFade.transforms() || geometry;
        prepared.transformedWipe = transforms && allowTransformedWipe;
        prepared.wipeFeather = std::isfinite(style.wipeFeather) ? std::max(style.wipeFeather, 0.f) : 0.f;
        if (style.postFilterEnabled && !style.postFilters.empty()) {
            using Kind = ::subtitle::skia::PostFilterKind;
            using Trigger = ::subtitle::skia::PostFilterTrigger;
            int singMin = std::numeric_limits<int>::max();
            int singMax = std::numeric_limits<int>::min();
            for (const auto& ch : line.chars) {
                if (ch.startMs < ch.endMs) {
                    singMin = std::min(singMin, ch.startMs);
                    singMax = std::max(singMax, ch.endMs);
                }
            }
            if (singMin > singMax) {
                singMin = prepared.startMs;
                singMax = prepared.startMs;
            }
            const float layoutScale = std::max(float(projected.height) / 1080.f, 0.25f);
            for (const auto& spec : style.postFilters) {
                const auto pfKind = spec.kind == "wave" ? Kind::Wave
                    : spec.kind == "turbulence" ? Kind::Turbulence
                    : spec.kind == "glitch" ? Kind::Glitch
                    : spec.kind == "bloom" ? Kind::Bloom
                    : spec.kind == "ink_bleed" ? Kind::InkBleed
                    : spec.kind == "line_boil" ? Kind::LineBoil
                    : spec.kind == "oil_paint" ? Kind::OilPaint
                    : spec.kind == "pixel_smear" ? Kind::PixelSmear
                    : spec.kind == "liquid_edge" ? Kind::LiquidEdge
                    : spec.kind == "afterimage" ? Kind::Afterimage
                    : spec.kind == "sand_diffusion" ? Kind::SandDiffusion
                    : spec.kind == "microlens" ? Kind::Microlens
                    : spec.kind == "grain_clumping" ? Kind::GrainClumping
                    : spec.kind == "film_wear" ? Kind::FilmWear
                    : spec.kind == "photocopy_loss" ? Kind::PhotocopyLoss
                    : spec.kind == "film_grain" ? Kind::FilmGrain
                    : spec.kind == "tape_distortion" ? Kind::TapeDistortion
                    : spec.kind == "directional_blur" ? Kind::DirectionalBlur
                    : spec.kind == "starburst" ? Kind::Starburst
                    : spec.kind == "pixel_sort" ? Kind::PixelSort
                    : spec.kind == "fluted_glass" ? Kind::FlutedGlass
                    : spec.kind == "radial_blur" ? Kind::RadialBlur
                    : spec.kind == "anamorphic_flare" ? Kind::AnamorphicFlare
                    : spec.kind == "gradient_map" ? Kind::GradientMap
                    : spec.kind == "posterize" ? Kind::Posterize
                    : spec.kind == "chromatic" ? Kind::Chromatic : Kind::None;
                if (pfKind == Kind::None || spec.strength <= 0.f) continue;
                const auto pfTrigger = spec.trigger == "singing" ? Trigger::Singing
                    : spec.trigger == "transition" ? Trigger::Transition : Trigger::Always;
                prepared.postFilters.filters.push_back({
                    pfKind, pfTrigger, spec.strength, spec.param, layoutScale, singMin, singMax,
                    line.entryDurationMs, line.exitDurationMs, spec.heatHaze, spec.starburstTwinkle, spec.gradientColors,
                    spec.dynamicSampling,
                });
            }
        }
        const bool pivots = transforms || utopia || (!style.vertical && !line.bursts.empty());
        if (line.scanlineEnabled) {
            const float halfWidth = std::max(style.scanlineWidth, 1.f) * .5f;
            using Mode = ::subtitle::skia::ScanlineColorMode;
            using Blend = ::subtitle::skia::ScanlineBlendMode;
            const auto mode = style.scanlineMode == "brighten" ? Mode::Brighten
                : style.scanlineMode == "follow_before" ? Mode::FollowBefore
                : style.scanlineMode == "follow_after" ? Mode::FollowAfter : Mode::Color;
            const auto blend = style.scanlineBlendMode == "screen" ? Blend::Screen
                : style.scanlineBlendMode == "add" ? Blend::Add : Blend::Normal;
            const auto color = style.scanlineMode == "role" ? style.scanlineRolePaint.color : style.scanlineColor;
            prepared.scanline = {true, halfWidth, {mode, argb(color), style.scanlineBrightness, blend},
                                 std::max(style.strokeWidth, 0.f) + std::max(style.stroke2Width, 0.f) + 4.f,
                                 std::max(style.stroke2Width, 0.f) * .5f + .5f,
                                 std::min(style.scanlineGlowRadius, halfWidth),
                                 style.vertical ? line.wipeReverse : style.rightToLeft != line.wipeReverse,
                                 annotated && features.contains("p07_ruby_scanline") && !(style.vertical && line.wipeReverse),
                                 style.vertical};
            prepared.scanline.energyPulse = style.scanlineEnergyPulse;
            if (features.contains("p07_scanline_shape") && style.scanlineShape != "band") {
                int lastCharEnd = line.endMs;
                for (const auto& cell : line.chars) lastCharEnd = std::max(lastCharEnd, cell.endMs);
                const auto color = prepared.scanline.paint.shade(argb(style.beforeFillPaint.color),
                                                                argb(style.afterFillPaint.color), true);
                const auto& shapeMode = style.scanlineShapeColorMode;
                const bool builtin = shapeMode == "default" || (shapeMode == "inherit" && style.scanlineMode == "default");
                RgbaColor base{std::uint8_t(color >> 16), std::uint8_t(color >> 8),
                               std::uint8_t(color), std::uint8_t(color >> 24)};
                if (shapeMode == "color" || shapeMode == "role") base = style.scanlineShapePaint.color;
                prepared.scanline.showBand = style.scanlineShapeBandEnabled;
                prepared.scanline.shape = ::subtitle::skia::ScanlineShape::make(
                    style.scanlineShape, base, style.scanlineWidth, style.fontSize,
                    line.displayWindows[0].startMs, line.displayWindows[0].endMs, lastCharEnd);
                if (builtin && prepared.scanline.shape.guidingStar()) {
                    prepared.scanline.shape.outer = {255, 161, 39, 255};
                    prepared.scanline.shape.inner = {255, 226, 131, 255};
                } else if (builtin) {
                    const bool flame = style.scanlineShape == "flame";
                    prepared.scanline.shape.outer = flame ? RgbaColor{232, 58, 18, 255} : RgbaColor{143, 211, 255, 255};
                    prepared.scanline.shape.inner = flame ? RgbaColor{255, 176, 46, 255} : RgbaColor{242, 248, 255, 255};
                    prepared.scanline.shape.core = flame ? RgbaColor{255, 241, 184, 255} : RgbaColor{255, 255, 255, 255};
                }
                if (style.scanlineShape == "image")
                    prepared.scanline.image = imageCache.scanline(style, projected.height);
            }
        }
        // vertical_solid_schema=1: the reverse flag means bottom-to-top on a column.
        prepared.vertical = style.vertical;
        prepared.wipeRightToLeft = style.vertical ? line.wipeReverse : style.rightToLeft != line.wipeReverse;
        if (style.vertical) {
            const auto rubyGroups = source.value("ruby_groups").toArray();
            if (!source.value("text_flow").isString() || source.value("text_flow").toString() != "vertical")
                throw BackendError("Skia 竖排最终方向无效");
        } else if (style.rightToLeft || source.contains("text_flow")) {
            if (!source.value("text_flow").isString()
                || source.value("text_flow").toString() != (style.rightToLeft ? "rtl" : "ltr"))
                throw BackendError("Skia 右至左单元排列的最终方向无效");
        }
        // The existing GPU places vertical columns from margins only; page offsets do not apply.
        if (!style.vertical)
            for (const auto& window : line.placementWindows)
                prepared.translations.push_back({window.startMs, window.endMs, window.offsetX, window.offsetY});
        int firstVisible = -1, firstImage = -1;
        for (int j = 0; j < cells.size(); ++j) {
            const auto cell = cells[j].toObject();
            const int clock = line.wipeReverse ? cells.size()-1-j : j;
            if ((line.wipeReverse && (!cell.value("clock_index").isDouble()
                    || cell.value("clock_index").toDouble(-1) != clock))
                || (!line.wipeReverse && cell.contains("clock_index")))
                throw BackendError("Skia 反向走字时钟所有权无效");
            const auto interval = intervals[clock].toArray();
            if (interval.size() != 2 || !interval[0].isDouble() || !interval[1].isDouble()
                || !std::isfinite(interval[0].toDouble()) || !std::isfinite(interval[1].toDouble())
                || std::floor(interval[0].toDouble()) != interval[0].toDouble()
                || std::floor(interval[1].toDouble()) != interval[1].toDouble()
                || interval[0].toDouble() < -86400000 || interval[1].toDouble() > 86400000
                || interval[1].toDouble() < interval[0].toDouble())
                throw BackendError("Skia 最终 IR 必须提供有效且完整的解析计时区间");
            const auto& paint = line.chars[j].styleIndex >= 0 ? projected.charStyles[line.chars[j].styleIndex] : style;
            // A script-slot override has no effect on non-Latin cells or guides.
            const bool latin = isLatinText(line.chars[j].text);
            const float strokeWidth = latin ? paint.latinStrokeWidth : paint.strokeWidth;
            const float stroke2Width = latin ? paint.latinStroke2Width : paint.stroke2Width;
            const auto beforeColor = argb(paint.beforeFillPaint.color);
            const auto afterColor = argb(paint.afterFillPaint.color);
            const double wipePad = std::floor(std::round(strokeWidth / glyphs.dpr) / 2);
            const auto& vector = line.chars[j].vectorGlyph;
            const auto glyphId = sourceChars[j].toObject().value("vector_glyph_id");
            if ((glyphId.isString() && !vector) || (vector && line.chars[j].text != L"\ufffc"))
                throw BackendError("Skia 导唱符缺少有效的来源轮廓引用");
            const auto& bitmap = line.chars[j].bitmapGuide;
            if (bitmap && (vector || line.chars[j].text != L"￼"))
                throw BackendError("Skia 图片导唱符来源无效");
            const auto text = QString::fromStdWString(line.chars[j].text);
            auto glyph = bitmap
                ? resolvedBitmapGuideCell(cell, *bitmap, imageCache, paint, glyphs.dpr, line.chars[clock].startMs,
                                          line.chars[clock].endMs, beforeColor, afterColor, wipePad,
                                          /*allowAnimation=*/true,
                                          features.contains("p08_bitmap_guide_shadow"), bitmapGradientGlow)
                : vector
                ? glyphs.vectorCell(cell, *vector, glyphId.toString(), paint.fontSize / glyphs.dpr, line.chars[clock].startMs,
                                    line.chars[clock].endMs, beforeColor, afterColor, wipePad)
                : glyphs.cell(cell, text, line.chars[clock].startMs,
                              line.chars[clock].endMs, beforeColor, afterColor, wipePad);
            if (style.vertical) {
                applyVerticalGeometry(glyph, cell, line.chars[j].text, verticalVersion, japaneseGlyphs,
                                      verticalTextCells, bool(vector), glyphs.dpr, glyphs);
            } else if (cell.contains("wipe_top") || cell.contains("wipe_bottom") || cell.contains("rotation_pivot_x")) {
                throw BackendError("Skia 横排单元不能携带竖排单元框");
            }
            if (outlineLayers > 0 && !glyph.path.isEmpty()) {
                // The existing GPU protects the body from any translucent fill
                // (including a translucent gradient stop), and the inner outline
                // from the outer ring when either is translucent.
                using ::subtitle::skia::paintNeedsBodyProtection;
                const bool bodyAlpha = paintNeedsBodyProtection(paint.beforeFillPaint)
                    || paintNeedsBodyProtection(paint.afterFillPaint);
                const bool strokeAlpha = paintNeedsBodyProtection(paint.beforeStrokePaint)
                    || paintNeedsBodyProtection(paint.afterStrokePaint);
                const auto beforeOutline = argb(paint.beforeStrokePaint.color);
                const auto afterOutline = argb(paint.afterStrokePaint.color);
                const bool expandedOuter = vector && !bodyAlpha && !strokeAlpha;
                glyphs.setOutlines(glyph, cell, strokeWidth, stroke2Width, beforeOutline, afterOutline,
                                   argb(paint.beforeStroke2Paint.color), argb(paint.afterStroke2Paint.color),
                                   bodyAlpha, bodyAlpha || strokeAlpha, expandedOuter);
            }
            glyph.wipePoints = resolvedSkiaWipePoints(cell, ir, line.chars[clock].startMs - int(interval[0].toDouble()), totalPoints);
            if (const auto end = resolvedSkiaWipeEnd(cell, ir)) {
                if (glyph.wipePoints.empty()) glyph.wipePoints = {{glyph.startMs, 0.f}, {glyph.endMs, 1.f}};
                glyph.wipePoints.back().position = *end;
                glyph.adjustedWipeEnd = true;
            }
            // Canonical layout cell and glyph-run box center.
            if (pivots || cell.contains("layout_left")) {
                const auto pivot = [&](const char* key) {
                    const auto value = cell.value(QLatin1String(key));
                    if (!value.isDouble() || !std::isfinite(value.toDouble()) || std::abs(value.toDouble()) > 1e6)
                        throw BackendError("Skia 逐字变换缺少有效的版面单元轴心");
                    return float(value.toDouble() * glyphs.dpr);
                };
                glyph.pivot = {pivot("layout_left"), pivot("layout_right"), pivot("pivot_y"), glyph.left, glyph.right};
                if (glyph.pivot.layoutRight < glyph.pivot.layoutLeft)
                    throw BackendError("Skia 逐字变换的版面单元轴心无效");
                const bool rolePivots = source.contains("role_effects");
                if (utopia || rolePivots)
                    glyph.pivot.baseline = verticalSinging ? glyph.pivot.centerY : pivot("baseline_y");
                if ((transforms || utopia || rolePivots) && (glyph.outline || glyph.outerOutline)) {
                    const auto ink = glyph.path.computeTightBounds();
                    glyph.pivot.inkLeft = ink.fLeft;
                    glyph.pivot.inkRight = ink.fRight;
                    glyph.pivot.wipePad = float(int(paint.strokeWidth) / 2);
                }
            } else if (cell.contains("layout_right") || cell.contains("pivot_y")) {
                throw BackendError("Skia 版面单元轴心缺少逐字特效能力声明");
            }
            // 部分字体的空格有单点轮廓，SkPath::isEmpty() 仍为假。保留排版和时钟，只跳过换码。
            if (scramble && !vector && !bitmap && !text.trimmed().isEmpty() && !glyph.path.getBounds().isEmpty()) {
                const int run = cell.value("run_index").toInt();
                const float embolden = float(cell.value("font_embolden_px").toDouble() * glyphs.dpr);
                auto alphabet = glyphs.scrambleAlphabet(run, glyph, embolden);
                if (!alphabet->empty()) {
                    // 横排半角符号和参考字幕一样靠单元起点对齐。窄字位只缩小，不撑宽标点。
                    const float em = glyphs.fonts[run].front()->shapingFont().getSize() * float(glyphs.dpr);
                    const float width = style.vertical ? em
                        : std::clamp(glyph.pivot.layoutRight - glyph.pivot.layoutLeft, 1.f, std::max(1.f, em * .64f));
                    const float x = style.vertical ? glyph.path.getBounds().centerX()
                        : (style.rightToLeft ? glyph.pivot.layoutRight - width * .5f : glyph.pivot.layoutLeft + width * .5f);
                    const float y = style.vertical ? (glyph.top + glyph.bottom) * .5f
                        : float(cell.value("baseline_y").toDouble() * glyphs.dpr);
                    prepared.scramble.letters.push_back({std::size_t(clock), std::move(alphabet), x, y, width,
                                                        style.vertical ? glyph.bottom - glyph.top : 0.f});
                }
            }
            applyCellInk(glyph, cell, line, paint.fontSize, paint.strokeWidth, glyphs.dpr);
            // Signals follow the first cell that wears the text style. A
            // NoDecor image carries no text decoration, so it is skipped
            // unless the line has nothing else to follow.
            const bool undecoratedImage = bitmap && bitmap->noDecor;
            if (!glyph.path.isEmpty() || glyph.bitmap) {
                if (firstVisible < 0 && !undecoratedImage) firstVisible = j;
                if (firstImage < 0) firstImage = j;
            }
            prepared.cells.push_back(std::move(glyph));
        }
        if (firstVisible < 0) firstVisible = firstImage;
        const auto* firstVisiblePaint = firstVisible < 0 ? nullptr
            : line.chars[firstVisible].styleIndex >= 0 ? &projected.charStyles[line.chars[firstVisible].styleIndex] : &style;
        const auto* lampPaint = style.litAppearanceMode == "role" && projected.litDecorStyle
            ? &*projected.litDecorStyle : firstVisiblePaint;
        const auto* volumePaint = style.volumeAppearanceMode == "role" && projected.volumeDecorStyle
            ? &*projected.volumeDecorStyle : firstVisiblePaint;
        const SkRect canvasBounds = SkRect::MakeWH(float(projected.width), float(projected.height));
        const SignalPaintContext signalPaintContext{imageCache, glyphs.dpr, projected.layoutReferenceScale, canvasBounds};
        prepared.shapeSignal = resolveShapeSignal(source, line, style, signalPaintContext, lampPaint);
        SkRect volumeTextInk = SkRect::MakeEmpty();
        std::optional<int> leftmostVolumeRole;
        if (style.volumeEnabled && line.volumeHead && style.volumeAppearanceMode != "custom") {
            const auto& palette = volumePaint ? *volumePaint : style;
            const auto paints = {&palette.beforeFillPaint, &palette.afterFillPaint, &palette.beforeStrokePaint,
                                 &palette.afterStrokePaint, &palette.beforeStroke2Paint, &palette.afterStroke2Paint,
                                 &palette.beforeDecorPaint, &palette.afterDecorPaint,
                                 &palette.beforeGlowPaint, &palette.afterGlowPaint};
            if (line.signalBandJoin
                || std::ranges::any_of(paints, [](const auto* paint) {
                       return paint->mode == "gradient_horizontal" || isMaterialMode(paint->mode);
                   })) {
                // Same rule as the volume paint: NoDecor images join only when
                // the line has nothing else.
                auto domains = collectRolePaintBounds(prepared, line, style, projected.charStyles,
                                                      projected.layoutReferenceScale, true, false);
                if (domains.roles.empty())
                    domains = collectRolePaintBounds(prepared, line, style, projected.charStyles,
                                                     projected.layoutReferenceScale, true);
                leftmostVolumeRole = domains.leftmostRole();
                if (leftmostVolumeRole) volumeTextInk = domains.forRole(*leftmostVolumeRole);
            }
        }
        prepared.volumeSignal = resolveVolumeSignal(source, line, style, signalPaintContext, volumePaint, volumeTextInk);
        const auto volumeBandLeft = line.signalBandJoin && prepared.volumeSignal && leftmostVolumeRole
            ? std::optional(prepared.volumeSignal->bars.front().rect.rect().left()) : std::nullopt;
        const int timingOffset = cells.isEmpty() ? 0
            : line.chars.front().startMs - int(intervals[0].toArray()[0].toDouble());
        auto rubyTransition = RubyTransition::None;
        if (fadeComposition || particleComposition || rubyUtopiaEntry) rubyTransition = RubyTransition::Fade;
        if (spinComposition) rubyTransition = RubyTransition::Spin;
        if (dripComposition) rubyTransition = RubyTransition::Drip;
        if (translationComposition) rubyTransition = RubyTransition::Translation;
        if (affineComposition || (particleComposition && (entryParticleKind == "flame" || exitParticleKind == "flame")))
            rubyTransition = RubyTransition::Affine;
        if (rubyUtopiaExit) rubyTransition = RubyTransition::UtopiaExit;
        // Any other per-character transition: readings follow their owner cell.
        if (rubyTransition == RubyTransition::None && annotated
            && (charEntry || charExit || geoEntry || geoExit || utopiaEntry || utopiaExit || scramble || hasCharacterMotion))
            rubyTransition = RubyTransition::Fade;
        std::optional<RolePaintBounds> rolePaintBounds;
        const bool gradientScanlineRole = line.scanlineEnabled && style.scanlineMode == "role"
            && isGradientMode(style.scanlineRolePaint.mode)
            && (features.contains("p07_scanline_role_gradient") || prepared.scanline.shape.guidingStar());
        const bool hasRubyGroups = !source.value("ruby_groups").toArray().isEmpty();
        if (roleBodyPaints || roleShadowPaints || gradientGlow || gradientScanlineRole || bodyShadowGradients
            || hasRubyGroups
            || features.contains("p06_ruby_horizontal_outline") || features.contains("p06_lower_ruby_static_gradient")
            || features.contains("p06_lower_ruby_outline_gradient") || features.contains("p06_lower_ruby_glow_gradient")
            || features.contains("p06_independent_ruby_fill") || features.contains("p06_lower_ruby_shadow_gradient")
            || features.contains("p06_ruby_gradient_shadow")) {
            rolePaintBounds = collectRolePaintBounds(prepared, line, style, projected.charStyles,
                                                     projected.layoutReferenceScale, staticTitle && roleBodyPaints);
            if (hasRubyGroups)
                joinRubyPaintBounds(*rolePaintBounds, source, line, style, projected.charStyles, glyphs.dpr);
        }
        if (rolePaintBounds && volumeBandLeft) {
            if (auto first = rolePaintBounds->roles.find(*leftmostVolumeRole); first != rolePaintBounds->roles.end()) {
                first->second.ink.fLeft = std::min(first->second.ink.left(), *volumeBandLeft);
                first->second.combinedInk.fLeft = std::min(first->second.combinedInk.left(), *volumeBandLeft);
            }
        }
        sk_sp<SkShader> roleGradient;
        if (gradientScanlineRole && !rolePaintBounds->line.isEmpty()) {
            const auto& ink = style.scanlineRolePaint.mode == "gradient_horizontal"
                ? rolePaintBounds->forRole(-1) : rolePaintBounds->line;
            roleGradient = ::subtitle::skia::lineGradient(style.scanlineRolePaint, ink, rolePaintBounds->outlinePad,
                                                         canvasBounds);
            for (auto& layers : prepared.scanline.gradients) layers = {roleGradient, roleGradient};
        }
        if (roleBodyPaints) {
            if (source.contains("body_gradient_bounds"))
                throw BackendError("Skia 角色画笔不能携带整行画笔范围");
            resolveRoleBodyPaints(prepared, line, style, projected.charStyles, *rolePaintBounds, imageCache,
                                  projected.layoutReferenceScale, roleOutlineGradients, roleOutlinePaints,
                                  canvasBounds);
        }
        prepared.rubyGroups = resolvedSkiaRubyGroups(source, ir, glyphs, projected, index, timingOffset,
            rubyTransition, imageCache, glowPaints, rolePaintBounds ? &*rolePaintBounds : nullptr,
            totalCells, totalGroups);
        if (prepared.wipeFeather > 0.f) {
            for (auto& group : prepared.rubyGroups) group.wipeFeather = prepared.wipeFeather;
        }
        resolveSkiaParticleAnchors(source.value("particle_box_height"), features, line, style,
                                   rubyParticles, particleSprites, imageCache, glyphs.dpr, prepared);
        const bool primaryOutline = style.strokeWidth > 0, secondaryOutline = style.stroke2Width > 0;
        // Drawn layers in before/after pairs: body, primary outline, outer ring.
        const PaintStyle* layers[] = {&style.beforeFillPaint, &style.afterFillPaint,
            primaryOutline ? &style.beforeStrokePaint : nullptr, primaryOutline ? &style.afterStrokePaint : nullptr,
            secondaryOutline ? &style.beforeStroke2Paint : nullptr, secondaryOutline ? &style.afterStroke2Paint : nullptr};
        const auto anyLayer = [&](auto&& predicate) {
            return std::ranges::any_of(layers, [&](const PaintStyle* paint) { return paint && predicate(*paint); });
        };
        const bool gradient = anyLayer([](const PaintStyle& p) { return p.mode != "solid" && p.mode != "image"; });
        const bool image = anyLayer([](const PaintStyle& p) { return p.mode == "image"; });
        const bool hasBitmapGuide = std::ranges::any_of(prepared.cells, [](const auto& cell) { return bool(cell.bitmap); });
        const bool staticShadowLine = line.entryAnimation == "none" && line.exitAnimation == "none";
        // Each role keeps its own shadow (or none) on every line, as in Direct2D.
        const bool inlineShadow = roleStaticShadow && hasInlineRoles;
        prepared.shadow = skiaStaticShadow(style);
        const auto prepareShadow = [&](auto& state, const PaintStyle& paint, bool after) {
            if (!state.enabled || paint.mode == "solid") return;
            const bool imagePaint = paint.mode == "image";
            // Painted shadows compose with every layout and animation; posed
            // cells paint them in line space like the static shadow.
            if (!imagePaint && !rolePaintBounds)
                throw BackendError("Skia 正文渐变阴影缺少绘制范围");
            if (imagePaint) {
                state.image = imageCache.fill(paint, projected.layoutReferenceScale);
                state.color = argb(paint.color);
            } else {
                if (!isMaterialMode(paint.mode) && !hasVisibleGradientStops(paint)) return;
                auto ink = rolePaintBounds->forBodyPaint(-1);
                if (hasBitmapGuide && ink.isEmpty()) {
                    for (const auto& cell : prepared.cells)
                        if (cell.bitmap) ink.join(cell.bitmap->box);
                } else if (paint.mode == "gradient_horizontal") {
                    // Bitmap artwork extends the horizontal paint span only.
                    for (const auto& cell : prepared.cells)
                        if (cell.bitmap) {
                            ink.fLeft = std::min(ink.fLeft, cell.bitmap->box.left());
                            ink.fRight = std::max(ink.fRight, cell.bitmap->box.right());
                        }
                }
                if (ink.isEmpty()) return;
                if (isMaterialMode(paint.mode))
                    state.material = ::subtitle::skia::surfaceMaterial(paint, ink, projected.layoutReferenceScale);
                else
                    state.shader = ::subtitle::skia::lineGradient(paint, ink, rolePaintBounds->outlinePad, canvasBounds);
            }
            if (hasBitmapGuide)
                for (auto& cell : prepared.cells) {
                    if (!cell.bitmap || !cell.bitmap->shadow[after].enabled) continue;
                    auto& bitmapShadow = cell.bitmap->shadow[after];
                    bitmapShadow = state;
                    if (state.material && paint.gradientSpace == "glyph")
                        bitmapShadow.material = ::subtitle::skia::surfaceMaterial(
                            paint, cell.bitmap->box, projected.layoutReferenceScale);
                    else if (!imagePaint && paint.gradientSpace == "glyph" && hasVisibleGradientStops(paint))
                        bitmapShadow.shader = ::subtitle::skia::lineGradient(
                            paint, cell.bitmap->box, rolePaintBounds->outlinePad, canvasBounds);
                }
        };
        prepareShadow(prepared.shadow.before, style.beforeDecorPaint, false);
        prepareShadow(prepared.shadow.after, style.afterDecorPaint, true);
        prepared.glow = skiaStaticGlow(style);
        const bool baseOwnsText = std::ranges::any_of(line.chars, [](const auto& cell) {
            return cell.styleIndex < 0 && !cell.bitmapGuide;
        });
        if (reverseBitmapLine || (inlineAvatars && !baseOwnsText)) {
            prepared.shadow = {};
            prepared.glow = {};
        }
        if (rubyUtopiaExit && (prepared.glow.before.radius > 0 || prepared.glow.after.radius > 0)) {
            // The animated halo uses a fixed line rectangle, including the
            // pen extent and the vertical paint pad used by the fill range.
            auto ink = SkRect::MakeEmpty();
            for (const auto& glyph : prepared.cells)
                if (!glyph.path.isEmpty()) ink.join(glyph.path.computeTightBounds());
            if (!ink.isEmpty()) {
                const float pad = ::subtitle::skia::outlineVisualPad(
                    style.strokeWidth, style.stroke2Width, projected.layoutReferenceScale);
                auto fill = ink.makeOutset(0.f, pad);
                fill.fLeft = std::min(fill.left(), prepared.rubySingingOrigin);
                for (const auto& glyph : prepared.cells)
                    fill.fRight = std::max(fill.right(), glyph.pivot.layoutRight);
                prepared.bodyGlowTransitionBounds = fill;
            }
        }
        const bool lineGradientGlow = gradientGlow
            && ((prepared.glow.before.radius > 0 && isGradientMode(style.beforeGlowPaint.mode))
                || (prepared.glow.after.radius > 0 && isGradientMode(style.afterGlowPaint.mode)));
        // Image-painted glows are drawn per style group with the image brush.
        const bool imageGlow = (usesImageGlow(style) && (prepared.glow.before.radius > 0 || prepared.glow.after.radius > 0))
            || std::ranges::any_of(line.chars, [&](const auto& cell) {
                return cell.styleIndex >= 0 && usesImageGlow(projected.charStyles[cell.styleIndex]);
            });
        if (lineGradientGlow || imageGlow || ((roleStaticGlow || ((latinPrimaryOutline || latinSecondaryOutline) && staticGlow))
            && (hasInlineRoles || roleFadedScanline))) {
            resolveRoleGlows(prepared, line, style, projected.charStyles,
                             gradientGlow && rolePaintBounds ? &*rolePaintBounds : nullptr, bitmapGradientGlow,
                             imageCache, projected.layoutReferenceScale, canvasBounds);
            prepared.glow = {};
        }
        const bool hasGlow = prepared.glow.before.radius || prepared.glow.after.radius;
        const bool roleGuideShadow = lineAnimation && (!hasInlineRoles || roleSinging)
            && roleVectorGuides && features.contains("p06_static_shadow") && !line.scanlineEnabled
            && !line.strokeFlashEnabled && line.bursts.empty();
        const auto usesGlyphShadow = [](const auto& state, const PaintStyle& paint) {
            return state.enabled && paint.gradientSpace == "glyph"
                && (isMaterialMode(paint.mode) || hasVisibleGradientStops(paint));
        };
        const bool baseGlyphShadow = rolePaintBounds && prepared.shadow.visible() &&
            (usesGlyphShadow(prepared.shadow.before, style.beforeDecorPaint)
             || usesGlyphShadow(prepared.shadow.after, style.afterDecorPaint));
        if ((roleGuideShadow && hasInlineRoles) || inlineShadow || baseGlyphShadow)
            resolveRoleShadows(prepared, line, style, projected.charStyles,
                               rolePaintBounds ? &*rolePaintBounds : nullptr,
                               imageCache, projected.layoutReferenceScale, canvasBounds);
        const bool hasShadow = prepared.shadow.before.enabled || prepared.shadow.after.enabled || !prepared.cellShadows.empty();
        const bool hasDecoration = hasGlow || hasShadow;
        // The band repaints the glyph stack above its existing static glow.
        const bool stationaryPaint = staticShadowLine && line.karaokeAnimation == "none"
            && !line.zoomPulseEnabled && !line.scanlineEnabled && !line.strokeFlashEnabled && line.bursts.empty();
        const bool staticPaintStack = stationaryPaint && !hasDecoration && !hasBitmapGuide && !annotated && !hasInlineRoles;
        const bool verticalPaints = staticPaintStack && style.vertical && !vectorGuides
            && features.contains("p06_vertical_body_paints");
        if (!roleBodyPaints && (gradient || image)) {
            // Image paints need no line domain: the existing GPU tiles them on the canvas.
            for (int i = 0; i < 6 && image; ++i)
                if (layers[i] && layers[i]->mode == "image")
                    (i < 2 ? prepared.images.body : i < 4 ? prepared.images.outline : prepared.images.outer)[i % 2]
                        = imageCache.fill(*layers[i], projected.layoutReferenceScale);
            if (gradient && std::ranges::any_of(prepared.cells, [](const auto& glyph) { return !glyph.path.isEmpty(); })) {
                const auto rect = source.value("body_gradient_bounds").toArray();
                if (rect.size() != 4 || std::ranges::any_of(rect, [](const auto& v) {
                        return !v.isDouble() || !std::isfinite(v.toDouble()) || std::abs(v.toDouble()) > 1e6;
                    }))
                    throw BackendError("Skia 正文渐变缺少有效的绘制范围");
                auto ink = SkRect::MakeLTRB(float(rect[0].toDouble() * glyphs.dpr), float(rect[1].toDouble() * glyphs.dpr),
                                           float(rect[2].toDouble() * glyphs.dpr), float(rect[3].toDouble() * glyphs.dpr));
                if (ink.isEmpty()) throw BackendError("Skia 正文渐变的绘制范围为空");
                if (verticalPaints && (std::abs(ink.top() - prepared.cells.front().top) > 1e-3f
                    || std::abs(ink.bottom() - prepared.cells.back().bottom) > 1e-3f))
                    throw BackendError("Skia 竖排画笔范围与列框不一致");
                if (verticalPaints && anyLayer([](const PaintStyle& paint) { return paint.mode == "gradient_horizontal"; })) {
                    // The column's y range is the cell grid. The horizontal gradient uses placed glyphs, including rotation.
                    auto placedInk = SkRect::MakeEmpty();
                    for (const auto& glyph : prepared.cells)
                        if (!glyph.path.isEmpty()) placedInk.join(glyph.path.computeTightBounds());
                    ink.fLeft = placedInk.left();
                    ink.fRight = placedInk.right();
                }
                // Every layer shares the line's visual pad at the layout reference scale.
                const float pad = verticalPaints ? 0.f : ::subtitle::skia::outlineVisualPad(
                    style.strokeWidth, style.stroke2Width, projected.layoutReferenceScale);
                if (hasRubyGroups && rolePaintBounds)
                    ink.join(rolePaintBounds->forBodyPaint(-1));
                auto horizontalInk = ink;
                if (volumeBandLeft) horizontalInk.fLeft = std::min(ink.left(), *volumeBandLeft);
                const auto gradientFor = [&](const PaintStyle& paint) {
                    return ::subtitle::skia::lineGradient(paint,
                        (paint.mode == "gradient_horizontal" && !paint.gradientAngleDeg.has_value())
                            ? horizontalInk : ink,
                        pad, canvasBounds);
                };
                const auto materialFor = [&](const PaintStyle& paint, const SkRect& rect) {
                    return ::subtitle::skia::surfaceMaterial(paint, rect, projected.layoutReferenceScale);
                };
                // Joined volume columns share the line's surface, so a line-wide material spans them too.
                auto materialInk = ink;
                if (volumeBandLeft) materialInk.fLeft = std::min(ink.left(), *volumeBandLeft);
                prepared.beforeGradient = gradientFor(style.beforeFillPaint);
                prepared.afterGradient = gradientFor(style.afterFillPaint);
                prepared.materials.body[0] = materialFor(style.beforeFillPaint, materialInk);
                prepared.materials.body[1] = materialFor(style.afterFillPaint, materialInk);
                if (primaryOutline) {
                    prepared.beforeOutlineGradient = gradientFor(style.beforeStrokePaint);
                    prepared.afterOutlineGradient = gradientFor(style.afterStrokePaint);
                    prepared.materials.outline[0] = materialFor(style.beforeStrokePaint, materialInk);
                    prepared.materials.outline[1] = materialFor(style.afterStrokePaint, materialInk);
                }
                if (secondaryOutline) {
                    prepared.beforeOuterGradient = gradientFor(style.beforeStroke2Paint);
                    prepared.afterOuterGradient = gradientFor(style.afterStroke2Paint);
                    prepared.materials.outer[0] = materialFor(style.beforeStroke2Paint, materialInk);
                    prepared.materials.outer[1] = materialFor(style.afterStroke2Paint, materialInk);
                }
                const auto isGlyphGradient = [](const PaintStyle& p) {
                    return isGradientMode(p.mode) && p.gradientSpace == "glyph";
                };
                const auto isGlyphMaterial = [](const PaintStyle& p) {
                    return isMaterialMode(p.mode) && p.gradientSpace == "glyph";
                };
                const auto isGlyphDomain = [&](const PaintStyle& p) {
                    return isGlyphGradient(p) || isGlyphMaterial(p);
                };
                if (anyLayer(isGlyphDomain)) {
                    for (auto& cell : prepared.cells) {
                        if (cell.path.isEmpty()) continue;
                        const SkRect cellInk = cell.path.computeTightBounds();
                        if (cellInk.isEmpty()) continue;
                        ::subtitle::skia::BodyPaint cellPaint;
                        cellPaint.images = prepared.images;
                        cellPaint.materials = prepared.materials;
                        const auto cellShader = [&](const PaintStyle& p, const sk_sp<SkShader>& fallback) {
                            return isGlyphGradient(p)
                                ? ::subtitle::skia::lineGradient(p, cellInk, pad, canvasBounds)
                                : fallback;
                        };
                        const auto cellMaterial = [&](const PaintStyle& p, const ::subtitle::skia::MaterialPaint& fallback) {
                            return isGlyphMaterial(p) ? materialFor(p, cellInk) : fallback;
                        };
                        cellPaint.gradients = {
                            cellShader(style.beforeFillPaint, prepared.beforeGradient),
                            cellShader(style.afterFillPaint, prepared.afterGradient),
                        };
                        cellPaint.materials.body[0] = cellMaterial(style.beforeFillPaint, prepared.materials.body[0]);
                        cellPaint.materials.body[1] = cellMaterial(style.afterFillPaint, prepared.materials.body[1]);
                        cellPaint.glyphSpace[2] = {isGlyphDomain(style.beforeFillPaint),
                                                   isGlyphDomain(style.afterFillPaint)};
                        if (primaryOutline) {
                            cellPaint.outlineGradients = {
                                cellShader(style.beforeStrokePaint, prepared.beforeOutlineGradient),
                                cellShader(style.afterStrokePaint, prepared.afterOutlineGradient),
                            };
                            cellPaint.materials.outline[0] = cellMaterial(
                                style.beforeStrokePaint, prepared.materials.outline[0]);
                            cellPaint.materials.outline[1] = cellMaterial(
                                style.afterStrokePaint, prepared.materials.outline[1]);
                            cellPaint.glyphSpace[1] = {isGlyphDomain(style.beforeStrokePaint),
                                                       isGlyphDomain(style.afterStrokePaint)};
                        }
                        if (secondaryOutline) {
                            cellPaint.outerGradients = {
                                cellShader(style.beforeStroke2Paint, prepared.beforeOuterGradient),
                                cellShader(style.afterStroke2Paint, prepared.afterOuterGradient),
                            };
                            cellPaint.materials.outer[0] = cellMaterial(
                                style.beforeStroke2Paint, prepared.materials.outer[0]);
                            cellPaint.materials.outer[1] = cellMaterial(
                                style.afterStroke2Paint, prepared.materials.outer[1]);
                            cellPaint.glyphSpace[0] = {isGlyphDomain(style.beforeStroke2Paint),
                                                       isGlyphDomain(style.afterStroke2Paint)};
                        }
                        cell.bodyPaintIndex = int(prepared.roleBodyPaints.size());
                        if (prepared.scanline.enabled)
                            for (int layer = 0; layer < 3; ++layer)
                                for (int phase = 0; phase < 2; ++phase) {
                                    const auto* paint = layers[2 * (2 - layer)
                                        + prepared.scanline.paint.sourceAfter(phase)];
                                    if (!paint) continue;
                                    const auto& domain = isGlyphGradient(*paint) ? cellInk : ink;
                                    cellPaint.scanlineGradients[layer][phase] = ::subtitle::skia::scanlineGradient(
                                        *paint, domain, pad, prepared.scanline.paint, canvasBounds);
                                    cellPaint.glyphScanline[layer][phase] = isGlyphGradient(*paint);
                                }
                        prepared.roleBodyPaints.push_back(std::move(cellPaint));
                    }
                }
                if (prepared.scanline.enabled)
                    for (int layer = 0; layer < 3; ++layer)
                        for (int phase = 0; phase < 2; ++phase) {
                            const auto* paint = layers[2 * (2 - layer) + prepared.scanline.paint.sourceAfter(phase)];
                            if (paint)
                                prepared.scanline.gradients[layer][phase] = ::subtitle::skia::scanlineGradient(
                                    *paint, paint->mode == "gradient_horizontal" ? horizontalInk : ink,
                                    pad, prepared.scanline.paint, canvasBounds);
                        }
            }
        }
        if (line.wipeReverse) {
            std::reverse(prepared.cells.begin(), prepared.cells.end());
            std::ranges::reverse(prepared.scramble.letters);
            // Per-cell role glows and shadows were resolved in source order.
            const auto last = prepared.cells.size() - 1;
            for (auto& group : prepared.roleGlows)
                for (auto& index : group.cells) index = last - index;
            std::reverse(prepared.cellShadows.begin(), prepared.cellShadows.end());
        }
        // Automatic motion and paint must resolve to the same visible cell.
        const bool automaticVolume = style.volumeAppearanceMode == "auto"
            || (style.volumeAppearanceMode == "role" && !projected.volumeDecorStyle);
        resolveRoleEffects(source, prepared, imageCache, glyphs.dpr, line.wipeReverse,
                           sourceChars, automaticVolume ? firstVisible : -1);
        // Falling entry particles can predate the text, and an exit burst may
        // continue after the last glyph. Include explicit role phases as well.
        for (const auto& role : prepared.roleEffects) {
            if (role.entry.durationMs > 0)
                prepared.particleVisibility.entryLeadMs = std::max(prepared.particleVisibility.entryLeadMs,
                    effects::fallEntryLeadMs(role.entry.effect));
            if (role.exit.durationMs > 0 && !prepared.particleVisibility.exitTail)
                prepared.particleVisibility.exitTail =
                    !scene::skiaParticleKindForTransition(QString::fromStdString(role.exit.effect), false).isEmpty();
        }
        attachGlassShapes(prepared);
        prepareShapeColors(prepared, line, style, roleGradient,
                           rolePaintBounds ? rolePaintBounds->outlinePad : 0.f, canvasBounds, imageCache);
        out.lines.push_back(std::move(prepared));
    }
    return out;
}
}
