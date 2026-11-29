#pragma once
#include "core/resolved_scene.h"
#include <QtCore/QJsonObject>
namespace krok::subtitle::native {
namespace scene { class SkiaResourceCache; class SkiaFontFileSnapshot; }
class SkiaImageFillCache;
::subtitle::skia::ResolvedSubtitleInput resolvedSkiaInput(const QJsonObject& ir, scene::SkiaResourceCache* = nullptr,
                                                       scene::SkiaFontFileSnapshot* = nullptr);
::subtitle::skia::ResolvedSubtitleInput resolvedSkiaSource(
    const QJsonObject& ir, SkiaImageFillCache&, const ::subtitle::skia::LineBandTexture* sharedBand = nullptr,
    bool staticTitle = false, scene::SkiaResourceCache* = nullptr, scene::SkiaFontFileSnapshot* = nullptr);
}
