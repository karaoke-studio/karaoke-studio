#include "scene/skia_resource_cache.h"
#include "scene/skia_text_projection.h"
#include "scene/skia_ir_projection.h"
#include "backends/skia/resolved_input.h"
#include "core/prepared_scene.h"
#include "core/solid_outline.h"
#include "include/core/SkPathBuilder.h"
#include <QtCore/QCoreApplication>
#include <QtCore/QJsonArray>
#include <QtCore/QJsonDocument>
#include <QtCore/QElapsedTimer>
#include <QtCore/QTemporaryFile>
#include <iostream>
#include <stdexcept>

using namespace krok::subtitle::native::scene;
void require(bool value, const char* message) { if (!value) throw std::runtime_error(message); }
int main(int argc, char** argv) {
    QCoreApplication app(argc, argv);
    try {
        if (app.arguments().contains("--scenes")) {
            const std::string bytes{std::istreambuf_iterator<char>(std::cin), std::istreambuf_iterator<char>()};
            const auto scenes = QJsonDocument::fromJson(QByteArray::fromStdString(bytes)).array();
            SkiaResourceCache cache;
            for (const auto& value : scenes) {
                const auto before = cache.stats();
                QElapsedTimer timer; timer.start();
                auto ir = value.toObject();
                ir.remove("skia_titles"); ir.remove("skia_extra_sources");
                const auto projection = skiaSceneFromIr(ir);
                const auto projectionMs = timer.nsecsElapsed() / 1e6;
                const auto fonts = loadSkiaFontResources(ir.value("skia_layout").toObject().value("fonts").toObject());
                const auto fontMs = timer.nsecsElapsed() / 1e6 - projectionMs;
                timer.restart();
                auto input = krok::subtitle::native::resolvedSkiaInput(value.toObject(), &cache);
                const auto inputMs = timer.nsecsElapsed() / 1e6;
                ::subtitle::skia::PreparedScene prepared(input);
                const auto after = cache.stats();
                const QJsonObject result{{"projection_ms", projectionMs}, {"font_io_ms", fontMs},
                    {"input_ms", inputMs}, {"scene_ms", timer.nsecsElapsed() / 1e6 - inputMs},
                    {"font_hits", qint64(after.fontHits-before.fontHits)}, {"font_misses", qint64(after.fontMisses-before.fontMisses)},
                    {"cell_hits", qint64(after.cellHits-before.cellHits)}, {"cell_misses", qint64(after.cellMisses-before.cellMisses)},
                    {"path_hits", qint64(after.pathHits-before.pathHits)}, {"outline_hits", qint64(after.outlineHits-before.outlineHits)},
                    {"font_bytes", qint64(after.fontBytes)}, {"geometry_bytes", qint64(after.geometryBytes)}};
                std::cout << QJsonDocument(result).toJson(QJsonDocument::Compact).constData() << '\n';
            }
            return 0;
        }
        SkiaResourceCache cache(1u << 20, 1u << 20, 4);
        auto base = SkPathBuilder().addOval(SkRect::MakeXYWH(0.1f, 0.3f, 20.4f, 30.6f)).detach();
        const auto matrix = SkMatrix::Translate(0.13f, -12.53f);
        auto positioned = cache.transform(base, matrix);
        require(positioned == base.makeTransform(matrix), "placement changed geometry");
        const auto stableId = positioned.getGenerationID();
        require(cache.transform(base, matrix).getGenerationID() == stableId, "placement identity was not reused");
        for (const bool body : {false, true}) {
            int builds = 0;
            const auto build = [&] { ++builds; return ::subtitle::skia::prepareOutlinePath(positioned, 3.7f, body); };
            auto outline = cache.outline(positioned, 3.7f, body, build);
            require(outline == ::subtitle::skia::prepareOutlinePath(positioned, 3.7f, body), "outline changed geometry");
            require(cache.outline(positioned, 3.7f, body, build).getGenerationID() == outline.getGenerationID(), "outline not reused");
            require(builds == 1, "cached outline was rebuilt");
        }
        for (int i = 0; i < 1000; ++i) {
            auto path = cache.transform(base, SkMatrix::Translate(float(i) / 7, 12));
            cache.outline(path, 2, false, [&] { return ::subtitle::skia::prepareOutlinePath(path, 2); });
            const auto stats = cache.stats();
            require(stats.geometryBytes <= (1u << 20), "cache budget exceeded");
        }
        require(cache.transform(base, matrix) == positioned, "evicted placement did not rebuild identically");
        require(cache.stats().pathHits && cache.stats().outlineHits, "resource cache never hit");
        if (app.arguments().size() > 1) {
            // Reuse first-read bytes within a transaction, including across
            // sources/faces, but revalidate every descriptor and every new
            // transaction even when the file path and size are unchanged.
            const auto original = SkiaFontFileSnapshot{}.read(app.arguments()[1]);
            QTemporaryFile copy;
            require(copy.open(), "font snapshot fixture could not open");
            require(copy.write(original.bytes) == original.bytes.size(), "font snapshot fixture write failed");
            copy.flush();
            QJsonObject descriptor{{"path", copy.fileName()}, {"sha256", QString::fromLatin1(original.sha256)}};
            SkiaFontFileSnapshot snapshot;
            const auto verified = loadSkiaFontResources({{"font", descriptor}}, &snapshot);
            auto changedBytes = original.bytes;
            changedBytes[changedBytes.size() - 1] ^= 1;
            copy.seek(0); copy.write(changedBytes); copy.flush();
            require(loadSkiaFontResources({{"font", descriptor}}, &snapshot).at("font") == verified.at("font"),
                    "same transaction did not share verified file");
            bool rejected = false;
            try { loadSkiaFontResources({{"font", descriptor}}); }
            catch (const std::exception&) { rejected = true; }
            require(rejected, "new transaction failed to detect changed font contents");
            descriptor.insert("sha256", QString(64, '0'));
            rejected = false;
            try { loadSkiaFontResources({{"font", descriptor}}, &snapshot); }
            catch (const std::exception&) { rejected = true; }
            require(rejected, "snapshot hit bypassed descriptor hash validation");
            const auto resources = loadSkiaFontResources({{"font", QJsonObject{{"path", app.arguments()[1]}}}});
            const auto run = QJsonObject{{"font_ids", QJsonArray{"font"}}, {"size", 48}};
            const auto first = skiaRunFonts(run, resources, &cache);
            require(skiaRunFonts(run, resources, &cache)[0] == first[0], "font instance not reused");
            const auto a = cache.cell("AA", first, "und", false, false, false);
            const auto again = cache.cell("AA", first, "und", false, false, false);
            require(a.outline.getGenerationID() == again.outline.getGenerationID(), "local glyph path not reused");
            require(skiaCellMetricsJson(a) == skiaCellMetricsJson(::subtitle::skia::text::shapeCell("AA", first)), "cached shaping changed metrics");
            auto changed = run; changed.insert("size", 64);
            require(skiaRunFonts(changed, resources, &cache)[0] != first[0], "font size did not invalidate");
            cache.cell("AA", first, "ja", false, false, false);
            require(cache.stats().cellMisses == 2 && cache.stats().cellHits == 1, "language did not invalidate");
        }
        std::cout << "bounded resource reuse and exact geometry passed\n";
        return 0;
    } catch (const std::exception& error) { std::cerr << error.what() << '\n'; return 1; }
}
