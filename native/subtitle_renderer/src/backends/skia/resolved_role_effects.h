#pragma once

class QJsonObject;
class QJsonArray;
namespace subtitle::skia { struct ResolvedLine; }

namespace krok::subtitle::native {
class SkiaImageFillCache;
void resolveRoleEffects(const QJsonObject& source, ::subtitle::skia::ResolvedLine& line,
                        SkiaImageFillCache& images, double dpr, bool reverse,
                        const QJsonArray& chars, int volumeOwner);
}
