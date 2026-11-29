#include "text_commands.h"
#include "../../scene/skia_text_projection.h"
#include "../../scene/skia_resource_cache.h"
#include "../../scene/skia_ir_contract.h"
#include "../../protocol/json_protocol.h"
#include <QtCore/QJsonArray>
#include <stdexcept>

namespace krok::subtitle::native::commands {
QJsonObject measureSkiaText(const QJsonObject& request, scene::SkiaResourceCache* cache) {
    if (request.value("skia_protocol").toDouble(-1) != scene::kSkiaProtocolVersion)
        throw std::runtime_error("Skia 批量度量的协议版本与 sidecar 不一致");
    if (!request.value("fonts").isObject() || !request.value("runs").isArray())
        throw std::runtime_error("Skia 批量度量缺少字体表或单元");
    const auto table = request.value("fonts").toObject();
    const auto runs = request.value("runs").toArray();
    if (table.isEmpty() || table.size() > 32 || runs.size() > 4096) throw std::runtime_error("Skia 度量批次大小超限");
    const auto resources = scene::loadSkiaFontResources(table);
    protocol::emitProgress("skia_font_resources", resources.size(), table.size());
    QJsonArray output;
    std::uint64_t totalCells = 0, totalTextBytes = 0;
    for (const auto& value : runs) totalCells += value.toObject().value("cells").toArray().size();
    if (totalCells > 65536) throw std::runtime_error("Skia 度量单元数量超限");
    std::uint64_t processedCells = 0;
    for (const auto& value : runs) {
        if (!value.isObject()) throw std::runtime_error("Skia 度量 run 必须为对象");
        const auto run = value.toObject();
        if (!run.value("cells").isArray() || !run.value("font_ids").isArray()) throw std::runtime_error("Skia 度量缺少单元或字体链");
        const auto fonts = scene::skiaRunFonts(run, resources, cache);
        QJsonArray cells;
        const auto inputCells = run.value("cells").toArray();
        for (const auto& cell : inputCells) {
            if (!cell.isString()) throw std::runtime_error("Skia 歌词单元必须为字符串");
            const auto text = cell.toString().toUtf8();
            totalTextBytes += text.size();
            if (totalTextBytes > 4u * 1024 * 1024) throw std::runtime_error("Skia 度量文本批次超过 4 MiB");
            const auto language = run.value("language").toString("und").toStdString();
            const bool rtl = run.value("rtl").toBool(), mixed = run.value("mixed_fallback").toBool();
            const bool notdef = run.value("allow_notdef_fallback").toBool();
            cells.append(scene::skiaCellMetricsJson(cache ? cache->cell(text.toStdString(), fonts, language, rtl, mixed, notdef)
                : ::subtitle::skia::text::shapeCell(text.toStdString(), fonts, language, rtl, mixed, notdef)));
            protocol::emitProgress("skia_text_metrics", ++processedCells, totalCells);
        }
        const auto& primary = *fonts.front();
        QJsonArray identities;
        for (const auto& font : fonts) identities.append(QString::fromStdString(font->identity()));
        output.append(QJsonObject{{"cells", cells}, {"font_chain", identities}, {"font_metrics", QJsonObject{
            {"font_identity", QString::fromStdString(primary.identity())},
            {"ascent", primary.ascent()}, {"descent", primary.descent()}, {"leading", primary.leading()},
            {"cap_height", primary.capHeight()}}}});
    }
    auto out = protocol::response(true, "text_measured");
    out.insert("skia_protocol", scene::kSkiaProtocolVersion);
    out.insert("backend", "skia"); out.insert("execution_target", "cpu_metrics");
    out.insert("gpu_initialized", false); out.insert("runs", output);
    return out;
}
}
