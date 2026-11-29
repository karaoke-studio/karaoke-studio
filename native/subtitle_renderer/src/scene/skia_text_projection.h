#pragma once
#include "text/shaped_cell.h"
#include <QtCore/QByteArray>
#include <QtCore/QJsonObject>
#include <map>

namespace krok::subtitle::native::scene {
class SkiaResourceCache;
// One preparation transaction, never retained across scene configurations.
// Different faces and sources may share the same freshly verified file bytes.
class SkiaFontFileSnapshot {
public:
    struct File { QByteArray bytes; QByteArray sha256; };
    File read(const QString& path);
private:
    std::map<QString, File> files_;
    qsizetype bytes_ = 0;
};
using FontResourceTable = std::map<QString, std::shared_ptr<const ::subtitle::skia::text::FontResource>>;
FontResourceTable loadSkiaFontResources(const QJsonObject&, SkiaFontFileSnapshot* = nullptr);
std::vector<std::shared_ptr<const ::subtitle::skia::text::FontInstance>> skiaRunFonts(
    const QJsonObject&, const FontResourceTable&, SkiaResourceCache* = nullptr);
QJsonObject skiaCellMetricsJson(const ::subtitle::skia::text::ShapedCell&);
}
