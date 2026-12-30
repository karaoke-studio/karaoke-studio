#include "resolved_input.h"
#include "image_fill_cache.h"
#include "resolved_visualizer.h"
#include "../../scene/skia_text_projection.h"
#include "../../model/backend_caps.h"
#include <QtCore/QJsonArray>
#include <algorithm>
#include <cmath>
#include <iterator>
#include <limits>

namespace krok::subtitle::native {
namespace {
struct SceneSize {
    qsizetype lines = 0;
    qsizetype cells = 0;
    qsizetype readings = 0;
};

QJsonObject bandOptions(const QJsonObject& source) {
    const auto style = source.value("style").toObject();
    QJsonObject result;
    for (auto it = style.constBegin(); it != style.constEnd(); ++it)
        if (it.key().startsWith(QLatin1String("line_band_"))) result.insert(it.key(), it.value());
    return result;
}

void countSource(const QJsonObject& source, const QJsonValue& screen, SceneSize& size) {
    if (source.value("screen") != screen || source.contains("skia_extra_sources"))
        throw BackendError("Skia 多轨尺寸不一致或包含嵌套来源");
    const auto layout = source.value("skia_layout").toObject().value("lines").toArray();
    if ((size.lines += layout.size()) > 4096) throw BackendError("Skia 多轨行数超限");
    for (const auto& value : layout) {
        const auto line = value.toObject();
        const auto readings = line.value("ruby_groups").toArray();
        if ((size.readings += readings.size()) > 4096) throw BackendError("Skia 多轨注音组总数超限");
        size.cells += line.value("cells").toArray().size();
        for (const auto& reading : readings)
            size.cells += reading.toObject().value("units").toArray().size();
        if (size.cells > 65536)
            throw BackendError("Skia 多轨字形单元总数超限");
    }
}
::subtitle::skia::ResolvedSubtitleInput resolvedLyricsInput(
    const QJsonObject& ir, SkiaImageFillCache& images, scene::SkiaResourceCache* resources,
    scene::SkiaFontFileSnapshot& fontFiles) {
    if (!ir.contains("skia_extra_sources")) return resolvedSkiaSource(ir, images, nullptr, false, resources, &fontFiles);

    const auto input = ir.value("skia_extra_sources");
    const auto extras = input.toArray();
    if (!input.isArray() || extras.isEmpty() || extras.size() > 15)
        throw BackendError("Skia 多轨配置缺少附加轨道或数量超限");
    auto primary = ir;
    primary.remove("skia_extra_sources");

    const auto screen = primary.value("screen");
    const auto sharedBand = bandOptions(primary);
    const bool hasBand = primary.value("skia_layout").toObject().contains("line_band_schema");
    SceneSize size;
    countSource(primary, screen, size);
    for (const auto& value : extras) {
        if (!value.isObject()) throw BackendError("Skia 附加轨道格式无效");
        const auto source = value.toObject();
        if (source.value("skia_layout").toObject().contains("line_band_schema") != hasBand
            || (hasBand && bandOptions(source) != sharedBand))
            throw BackendError("Skia 多轨行背景带必须共享场景素材与装饰");
        countSource(source, screen, size);
    }

    auto result = resolvedSkiaSource(primary, images, nullptr, false, resources, &fontFiles);
    result.lines.reserve(size.lines);
    for (const auto& value : extras) {
        auto source = resolvedSkiaSource(value.toObject(), images, hasBand ? &result.lineBand : nullptr, false, resources, &fontFiles);
        if (source.viewport != result.viewport)
            throw BackendError("Skia 多轨字幕视口不一致");
        result.lines.insert(result.lines.end(), std::make_move_iterator(source.lines.begin()),
                            std::make_move_iterator(source.lines.end()));
    }
    return result;
}

std::vector<::subtitle::skia::ResolvedLine::TitleWindow> titleWindows(const QJsonValue& value) {
    const auto windows = value.toArray();
    if (windows.isEmpty() || windows.size() > 256) throw BackendError("Skia 标题显示窗数量无效");
    std::vector<::subtitle::skia::ResolvedLine::TitleWindow> result;
    result.reserve(windows.size());
    const auto integer = [](const QJsonValue& field) {
        const auto n = field.toDouble(std::numeric_limits<double>::quiet_NaN());
        if (!std::isfinite(n) || std::floor(n) != n || n < 0 || n > std::numeric_limits<int>::max())
            throw BackendError("Skia 标题显示窗时间无效");
        return int(n);
    };
    for (const auto& item : windows) {
        const auto window = item.toArray();
        if (window.size() != 4) throw BackendError("Skia 标题显示窗格式无效");
        const auto start = integer(window[0]), end = integer(window[1]);
        if (start >= end) throw BackendError("Skia 标题显示窗长度无效");
        result.push_back({start, end, integer(window[2]), integer(window[3])});
    }
    return result;
}
}

::subtitle::skia::ResolvedSubtitleInput resolvedSkiaInput(const QJsonObject& ir, scene::SkiaResourceCache* resources,
                                                       scene::SkiaFontFileSnapshot* sharedFontFiles) {
    SkiaImageFillCache images;
    scene::SkiaFontFileSnapshot localFontFiles;
    auto& fontFiles = sharedFontFiles ? *sharedFontFiles : localFontFiles;
    if (!ir.contains("skia_titles")) {
        auto result = resolvedLyricsInput(ir, images, resources, fontFiles);
        result.visualizer = resolveAudioVisualizer(ir.value("audio_visualizer"), fontFiles);
        return result;
    }
    const auto titles = ir.value("skia_titles").toArray();
    if (titles.isEmpty()) throw BackendError("Skia 标题数量无效");
    auto lyrics = ir;
    lyrics.remove("skia_titles");
    auto result = resolvedLyricsInput(lyrics, images, resources, fontFiles);

    std::vector<::subtitle::skia::ResolvedLine> lines;
    lines.reserve(titles.size() + result.lines.size());
    // The existing GPU paints later title entries below earlier ones.
    SceneSize size;
    for (qsizetype index = titles.size(); index > 0; --index) {
        const auto title = titles.at(index - 1).toObject();
        const auto source = title.value("source").toObject();
        // A title with other entry or exit animations carries timed lines, one set per window.
        const bool timed = !title.contains("windows");
        auto windows = timed ? std::vector<::subtitle::skia::ResolvedLine::TitleWindow>{}
                             : titleWindows(title.value("windows"));
        const auto entry = title.value("entry_effect").toString(QStringLiteral("fade"));
        const auto exit = title.value("exit_effect").toString(QStringLiteral("fade"));
        if (entry != "fade" && entry != "crystal_shatter")
            throw BackendError("Skia 标题入场效果无效");
        if (exit != "fade" && exit != "crystal_shatter")
            throw BackendError("Skia 标题退场效果无效");
        countSource(source, ir.value("screen"), size);
        auto prepared = resolvedSkiaSource(source, images, nullptr, /*staticTitle=*/!timed, resources, &fontFiles);
        if (prepared.lines.empty() || (!timed && prepared.lines.size() > 32)
            || !prepared.viewport.isIdentity() || prepared.lineBand.image)
            throw BackendError("Skia 标题布局无效");
        ::subtitle::skia::ResolvedLine::TitlePlacement placement;
        if (title.contains("placement")) {
            const auto values = title.value("placement").toArray();
            if (values.size() != 4) throw BackendError("Skia 标题摆放参数无效");
            const auto number = [&](int slot) {
                return float(values.at(slot).toDouble(std::numeric_limits<double>::quiet_NaN()));
            };
            placement = {number(0), number(1), number(2), number(3)};
            placement.visualizerLayer = title.value("visualizer_layer").toBool();
            if (!(placement.scale > 0 && placement.scale <= 8192)
                || !(std::abs(placement.x) <= 1.e8f && std::abs(placement.y) <= 1.e8f)
                || !(placement.opacity >= 0 && placement.opacity <= 1))
                throw BackendError("Skia 标题摆放参数无效");
        }
        for (auto& line : prepared.lines) {
            line.title = true;
            line.titlePlacement = placement;
            if (timed) {
                lines.push_back(std::move(line));
                continue;
            }
            if (line.cells.empty() || line.animation.active() || !line.rubyGroups.empty() || !line.particles.empty())
                throw BackendError("Skia 标题必须使用静态文字布局");
            line.titleWindows = windows;
            if (entry == "crystal_shatter")
                line.visualEntry.kind = ::subtitle::skia::VisualExitKind::Crystal;
            if (exit == "crystal_shatter")
                line.visualExit.kind = ::subtitle::skia::VisualExitKind::Crystal;
            lines.push_back(std::move(line));
        }
    }
    lines.insert(lines.end(), std::make_move_iterator(result.lines.begin()), std::make_move_iterator(result.lines.end()));
    result.lines = std::move(lines);
    result.visualizer = resolveAudioVisualizer(ir.value("audio_visualizer"), fontFiles);
    return result;
}
}
