#pragma once
#include "core/resolved_scene.h"
#include "text/font_instance.h"
#include "include/core/SkMatrix.h"
#include "../../model/glyph_resources.h"
#include <QtCore/QJsonObject>
#include <QtCore/QString>
#include <map>
#include <memory>
#include <string>
#include <tuple>
#include <vector>

namespace krok::subtitle::native {
namespace scene { class SkiaResourceCache; }
struct TextLine;
void applyCellInk(::subtitle::skia::ResolvedCell&, const QJsonObject& owner, const TextLine&,
                  float fontSize, float strokeWidth, double dpr);
// The existing GPU's M/L/C/Q/Z geometry at max(size, 1) / unitsPerEm (winding, y-down).
SkPath vectorGlyphPath(const VectorGlyph& glyph, double size);
struct ResolvedGlyphContext {
    using Fonts = std::vector<std::shared_ptr<const ::subtitle::skia::text::FontInstance>>;
    std::vector<Fonts> fonts;
    std::vector<std::string> languages;
    std::vector<bool> mixedFallback;
    std::vector<bool> allowNotdefFallback;
    double dpr = 1;
    scene::SkiaResourceCache* resources = nullptr;
    SkPath transform(const SkPath&, const SkMatrix&) const;
    SkPath outline(const SkPath&, float width, bool includeBody = false) const;
    void setOutlines(::subtitle::skia::ResolvedCell&, const QJsonObject& owner, float inner, float outer,
                     std::uint32_t before, std::uint32_t after, std::uint32_t before2, std::uint32_t after2,
                     bool protectBody, bool protectInner, bool expandOuter = false) const;
    std::shared_ptr<const ::subtitle::skia::ScrambleAlphabet> scrambleAlphabet(
        int run, const ::subtitle::skia::ResolvedCell&, float embolden);
    std::map<std::tuple<int, float, float, bool, float, float, float>,
             std::shared_ptr<const ::subtitle::skia::ScrambleAlphabet>> scrambleFonts;
    ::subtitle::skia::ResolvedCell cell(const QJsonObject&, const QString& text, int startMs, int endMs,
                                     std::uint32_t before, std::uint32_t after, double wipePad = 0) const;
    // vector_guide_schema=1: an authored guide outline at logical font size.
    ::subtitle::skia::ResolvedCell vectorCell(const QJsonObject&, const VectorGlyph&, const QString& glyphId,
                                           double size, int startMs, int endMs,
                                           std::uint32_t before, std::uint32_t after, double wipePad) const;
};
}
