#include "resolved_glyph.h"
#include "core/stroke_flash.h"
#include "../../model/text_line.h"
#include "../../scene/paint_projection.h"
#include "../render_backend.h"
#include "../../scene/skia_text_projection.h"
#include "../../scene/skia_resource_cache.h"
#include "core/solid_outline.h"
#include "include/core/SkMatrix.h"
#include "include/core/SkPathBuilder.h"
#include <QtCore/QJsonArray>
#include <cmath>
#include <string_view>

namespace krok::subtitle::native {
namespace {
bool near(const QJsonValue& value, double expected) {
    return value.isDouble() && std::isfinite(value.toDouble()) && std::abs(value.toDouble() - expected) <= 1e-3;
}
double finite(const QJsonObject& o, const char* key) {
    const auto v = o.value(QLatin1String(key));
    const double n = v.toDouble();
    if (!v.isDouble() || !std::isfinite(n) || std::abs(n) > 1e6)
        throw BackendError(std::string("Skia 最终几何无效：") + key);
    return n;
}
void same(const QJsonValue& expected, const QJsonValue& actual, const QString& key = {}) {
    // Canonical snapshots normally match exactly. Let Qt compare their value
    // trees without rebuilding key lists and recursively converting each node.
    // Numeric differences still use the established tolerance below.
    if (expected == actual) return;
    bool valid = expected.type() == actual.type();
    if (valid && actual.isObject()) {
        const auto a = actual.toObject(), e = expected.toObject();
        if (a.keys() != e.keys()) valid = false;
        else for (auto it = a.begin(); it != a.end(); ++it) same(e.value(it.key()), it.value(), it.key());
    } else if (valid && actual.isArray()) {
        const auto a = actual.toArray(), e = expected.toArray();
        if (a.size() != e.size()) valid = false;
        else for (int i = 0; i < a.size(); ++i) same(e[i], a[i], key);
    } else if (valid && actual.isDouble()) {
        const bool discrete = key == "id" || key == "cluster_start" || key == "cluster_end" || key == "selected_font"
            || key == "font_index" || key == "byte_start" || key == "byte_end";
        valid = std::isfinite(expected.toDouble()) && std::isfinite(actual.toDouble())
            && std::abs(expected.toDouble() - actual.toDouble()) <= (discrete ? 0 : 1e-4);
    } else if (valid) valid = expected == actual;
    if (!valid) throw BackendError("Skia 最终 IR 的字体度量或 cluster 快照已失配");
}
}
void applyCellInk(::subtitle::skia::ResolvedCell& glyph, const QJsonObject& owner, const TextLine& line,
                  float fontSize, float strokeWidth, double dpr) {
    auto enabled = line.strokeFlashEnabled;
    glyph.strokeFlashColor = line.strokeFlashColor;
    glyph.strokeFlashStrength = line.strokeFlashStrength;
    if (owner.contains("role_ink")) {
        const auto ink = owner.value("role_ink").toObject();
        if (ink.contains("no_wipe")) glyph.roleNoWipe = ink.value("no_wipe").toBool();
        if (ink.contains("feather_px"))
            glyph.roleFeather = float(std::max(0., finite(ink, "feather_px")) * dpr);
        if (ink.contains("flash_pct")) {
            glyph.strokeFlashStrength = float(std::clamp(finite(ink, "flash_pct"), 0., 100.) / 100.);
            enabled = glyph.strokeFlashStrength > 0.f;
            if (enabled) glyph.strokeFlashColor = scene::projectColor(ink.value("flash_color").toString(), "#FFFFFF");
        }
    }
    if (enabled && !glyph.path.isEmpty())
        glyph.strokeFlashWidth = ::subtitle::skia::strokeFlashBaseWidth(fontSize, strokeWidth);
}

SkPath ResolvedGlyphContext::transform(const SkPath& path, const SkMatrix& matrix) const {
    return resources ? resources->transform(path, matrix) : path.makeTransform(matrix);
}
SkPath ResolvedGlyphContext::outline(const SkPath& path, float width, bool includeBody) const {
    const auto build = [&] { return ::subtitle::skia::prepareOutlinePath(path, width, includeBody); };
    return resources ? resources->outline(path, width, includeBody, build) : build();
}
void ResolvedGlyphContext::setOutlines(
        ::subtitle::skia::ResolvedCell& glyph, const QJsonObject& owner, float inner, float outer,
        std::uint32_t before, std::uint32_t after, std::uint32_t before2, std::uint32_t after2,
        bool protectBody, bool protectInner, bool expandOuter) const {
    using ::subtitle::skia::SolidOutline;
    float widths[2][2] = {{inner, outer}, {inner, outer}};
    if (owner.contains("phase_outlines")) {
        const auto phases = owner.value("phase_outlines").toArray();
        if (phases.size() != 2) throw BackendError("Skia 描边宽度格式无效");
        for (int i = 0; i < 2; ++i) {
            const auto pair = phases[i].toArray();
            if (pair.size() != 2) throw BackendError("Skia 描边宽度格式无效");
            for (int layer = 0; layer < 2; ++layer) {
                const double px = pair[layer].toDouble(-1) * dpr;
                if (!std::isfinite(px) || px < 0 || px > (layer ? outer : inner) + 1e-3)
                    throw BackendError("Skia 描边宽度超出布局范围");
                widths[i][layer] = float(px);
            }
        }
    }
    const auto build = [&](float a, float b, bool fill, std::uint32_t unsung, std::uint32_t sung,
                           bool protect, bool pose) -> std::optional<SolidOutline> {
        const float wide = std::max(a, b);
        if (wide <= 0) return std::nullopt;
        SolidOutline result{outline(glyph.path, wide, fill), unsung, sung, protect, wide, pose, {}};
        if (a != b) {
            const float thin = std::min(a, b);
            result.narrow = SolidOutline::Narrow{thin > 0 ? outline(glyph.path, thin, fill) : SkPath{},
                                                 thin, b < a};
        }
        return result;
    };
    glyph.outline = build(widths[0][0], widths[1][0], !protectBody, before, after, protectBody, false);
    const auto total = [&](int i) { return widths[i][1] > 0 ? widths[i][0] + widths[i][1] : 0.f; };
    glyph.outerOutline = build(total(0), total(1), expandOuter, before2, after2, protectInner, expandOuter);
    if (owner.contains("outline_blur")) {
        const auto phases = owner.value("outline_blur").toArray();
        if (phases.size() != 2) throw BackendError("Skia 描边柔化参数无效");
        float radii[2][2];
        for (int i = 0; i < 2; ++i) {
            const auto pair = phases[i].toArray();
            if (pair.size() != 2) throw BackendError("Skia 描边柔化参数无效");
            for (int layer = 0; layer < 2; ++layer) {
                const double px = pair[layer].toDouble(-1);
                if (!std::isfinite(px) || px < 0 || px > 1024) throw BackendError("Skia 描边柔化参数无效");
                radii[i][layer] = float(px * dpr);
            }
        }
        if (glyph.outline) glyph.outline->setBlur(radii[0][0], radii[1][0]);
        if (glyph.outerOutline) glyph.outerOutline->setBlur(radii[0][1], radii[1][1]);
    }
}

std::shared_ptr<const ::subtitle::skia::ScrambleAlphabet> ResolvedGlyphContext::scrambleAlphabet(
        int run, const ::subtitle::skia::ResolvedCell& cell, float embolden) {
    const float stroke = cell.outline ? cell.outline->width : 0.f;
    const float outer = cell.outerOutline ? cell.outerOutline->width : 0.f;
    const bool fillStroke = cell.outline && !cell.outline->protectBody;
    const float thin = cell.outline && cell.outline->narrow ? cell.outline->narrow->width : 0.f;
    const float thinOuter = cell.outerOutline && cell.outerOutline->narrow ? cell.outerOutline->narrow->width : 0.f;
    auto& cached = scrambleFonts[{run, stroke, outer, fillStroke, embolden, thin, thinOuter}];
    if (cached) return cached;
    // ASCII 单字符直接读正文所用的精细轮廓和显式回退链。缺字不抽中 .notdef。
    auto alphabet = std::make_shared<::subtitle::skia::ScrambleAlphabet>();
    constexpr std::string_view symbols = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!@#$%^&*+-=<>?/[]{}|~";
    for (const auto ch : symbols) {
        for (const auto& font : fonts[run]) {
            const auto id = font->shapingFont().unicharToGlyph(ch);
            if (!id) continue;
            const auto shape = font->glyphGeometry(id);
            if (!shape.path || shape.path->isEmpty()) continue;
            const auto scale = SkMatrix::Scale(float(dpr) * font->horizontalScale(), float(dpr));
            auto body = transform(*shape.path, scale);
            if (embolden > 0.f) body = outline(body, embolden, true);
            const auto ink = body.computeTightBounds();
            if (ink.isEmpty()) continue;
            alphabet->push_back({body, stroke ? outline(body, stroke, fillStroke) : SkPath{},
                                 outer ? outline(body, outer) : SkPath{}, ink,
                                 thin ? outline(body, thin, fillStroke) : SkPath{},
                                 thinOuter ? outline(body, thinOuter) : SkPath{}});
            break;
        }
    }
    return cached = std::move(alphabet);
}
::subtitle::skia::ResolvedCell ResolvedGlyphContext::cell(const QJsonObject& cell, const QString& sourceText,
    int start, int end, std::uint32_t before, std::uint32_t after, double wipePad) const {
    const auto runValue = cell.value("run_index");
    const auto runIndex = runValue.toDouble(-1);
    if (!runValue.isDouble() || !std::isfinite(runIndex) || std::floor(runIndex) != runIndex
        || runIndex < 0 || runIndex >= fonts.size())
        throw BackendError("Skia 最终单元引用了无效字体实例");
    const auto text = sourceText.toUtf8();
    const bool allowNotdef = int(runIndex) < int(allowNotdefFallback.size()) && allowNotdefFallback[int(runIndex)];
    auto shaped = resources
        ? resources->cell(text.toStdString(), fonts[int(runIndex)], languages[int(runIndex)],
                          false, mixedFallback[int(runIndex)], allowNotdef)
        : ::subtitle::skia::text::shapeCell(text.toStdString(), fonts[int(runIndex)], languages[int(runIndex)],
                                           false, mixedFallback[int(runIndex)], allowNotdef);
    same(cell.value("metrics"), scene::skiaCellMetricsJson(shaped));
    if (!shaped.outlineAvailable) throw BackendError("Skia 当前绘制仅支持有矢量轮廓的字体单元");
    const auto x = finite(cell, "origin_x"), y = finite(cell, "baseline_y");
    const auto left = finite(cell, "wipe_left"), right = finite(cell, "wipe_right");
    if (right < left || (!shaped.ink.isEmpty()
        && (std::abs(left - x - shaped.ink.left() + wipePad) > 1e-4
            || std::abs(right - x - shaped.ink.right() - wipePad) > 1e-4)))
        throw BackendError("Skia 最终走字边界与字形墨迹不一致");
    // Extra ink belongs to the glyph itself. Expand the unplaced path once
    // so both outlines, shadows and animated poses see the same silhouette.
    const double extra = cell.contains("font_embolden_px") ? finite(cell, "font_embolden_px") : 0.;
    if (extra < 0 || extra > 120.) throw BackendError("Skia 笔画加粗宽度无效");
    const bool expand = extra > 0. && !shaped.outline.isEmpty();
    const auto body = expand ? outline(shaped.outline, float(extra), true) : shaped.outline;
    auto path = transform(body, SkMatrix::Translate(float(x), float(y)));
    path = transform(path, SkMatrix::Scale(float(dpr), float(dpr)));
    const double pad = expand ? extra * .5 : 0.;
    return {path, float((left - pad) * dpr), float((right + pad) * dpr), start, end, before, after};
}
SkPath vectorGlyphPath(const VectorGlyph& glyph, double size) {
    const float scale = std::max(float(size), 1.0f) / std::max(glyph.unitsPerEm, 1.0f);
    SkPathBuilder builder(SkPathFillType::kWinding);
    bool open = false;
    for (const auto& command : glyph.commands) {
        const auto point = [&](std::size_t i) { return SkPoint::Make(command.values[i] * scale, command.values[i + 1] * scale); };
        if (command.kind == 'M' && command.values.size() == 2) {
            // Guides describe filled silhouettes. SVG import through Qt's path loader
            // loses Z markers, including in existing projects. Close each filled
            // contour so outline expansion joins its ends instead of capping them.
            // D2D's filled-ring outline expansion uses the same implicit closure.
            if (open) builder.close();
            builder.moveTo(point(0));
            open = true;
        }
        else if (command.kind == 'L' && command.values.size() == 2 && open) builder.lineTo(point(0));
        else if (command.kind == 'C' && command.values.size() == 6 && open) builder.cubicTo(point(0), point(2), point(4));
        else if (command.kind == 'Q' && command.values.size() == 4 && open) builder.quadTo(point(0), point(2));
        else if (command.kind == 'Z' && open) { builder.close(); open = false; }
    }
    if (open) builder.close();
    SkPath path = builder.detach();
    if (!path.isFinite()) throw BackendError("Skia 导唱符轮廓包含非有限坐标");
    return path;
}
// Zoom scales the shared outline at the role's font size. Per-cell margins
// are logical pixels, applied after zoom and before the output DPR.
::subtitle::skia::ResolvedCell ResolvedGlyphContext::vectorCell(const QJsonObject& cell, const VectorGlyph& glyph,
                                                              const QString& glyphId, double size,
                                                              int start, int end, std::uint32_t before, std::uint32_t after,
                                                              double wipePad) const {
    if (!std::isfinite(size) || size <= 0 || size > 4096 || glyph.commands.empty() || glyph.commands.size() > 65536)
        throw BackendError("Skia 导唱符尺寸或轮廓无效");
    const auto metrics = cell.value("metrics").toObject();
    double dx = 0, dy = 0, rightMargin = 0;
    if (metrics.contains("vector_layout")) {
        const auto layout = metrics.value("vector_layout").toObject();
        const auto zoom = finite(layout, "zoom_percent");
        if (zoom < 1 || size * zoom / 100 > 4096)
            throw BackendError("Skia 导唱符尺寸或轮廓无效");
        size = std::max(size * zoom / 100, 1.0);
        dx = finite(layout, "margin_left_px");
        dy = -finite(layout, "margin_bottom_px");
        rightMargin = finite(layout, "margin_right_px");
    }
    std::string identity;
    const auto append = [&](const auto& value) {
        identity.append(reinterpret_cast<const char*>(&value), sizeof(value));
    };
    append(size); append(glyph.unitsPerEm);
    for (const auto& command : glyph.commands) {
        append(command.kind);
        append(command.values.size());
        for (const auto value : command.values) append(value);
    }
    const SkPath path = resources ? resources->sourcePath(identity, [&] { return vectorGlyphPath(glyph, size); })
                                 : vectorGlyphPath(glyph, size);
    const SkRect ink = path.isEmpty() ? SkRect::MakeEmpty() : path.computeTightBounds().makeOffset(float(dx), float(dy));
    const double width = std::max(size * std::max(glyph.advanceWidth, 0.0f) / std::max(glyph.unitsPerEm, 1.0f), 1.0);
    const double advance = std::max(width + dx + rightMargin, 0.0);
    const auto inkValue = metrics.value("ink").toArray();
    if (glyphId.isEmpty() || metrics.value("vector_glyph_id").toString() != glyphId
        || metrics.value("font_identity").toString() != QStringLiteral("vector:") + glyphId
        || !metrics.value("glyphs").isArray()
        || !metrics.value("glyphs").toArray().isEmpty() || !near(metrics.value("advance"), advance) || inkValue.size() != 4
        || !near(inkValue[0], ink.left()) || !near(inkValue[1], ink.top())
        || !near(inkValue[2], ink.right()) || !near(inkValue[3], ink.bottom()))
        throw BackendError("Skia 导唱符度量快照与轮廓不一致");
    const auto x = finite(cell, "origin_x"), y = finite(cell, "baseline_y");
    const auto left = finite(cell, "wipe_left"), right = finite(cell, "wipe_right");
    if (right < left || (!ink.isEmpty() && (std::abs(left - x - ink.left() + wipePad) > 1e-3
                                            || std::abs(right - x - ink.right() - wipePad) > 1e-3)))
        throw BackendError("Skia 导唱符走字边界与轮廓墨迹不一致");
    auto positioned = transform(path, SkMatrix::Translate(float(x + dx), float(y + dy)));
    positioned = transform(positioned, SkMatrix::Scale(float(dpr), float(dpr)));
    return {positioned, float(left * dpr), float(right * dpr), start, end, before, after};
}
}
