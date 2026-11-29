#include "skia_text_projection.h"
#include "skia_resource_cache.h"
#include <QtCore/QCryptographicHash>
#include <QtCore/QFile>
#include <QtCore/QJsonArray>
#include <algorithm>
#include <bit>
#include <cmath>
#include <mutex>
#include <stdexcept>

namespace krok::subtitle::native::scene {
SkiaFontFileSnapshot::File SkiaFontFileSnapshot::read(const QString& path) {
    if (const auto found = files_.find(path); found != files_.end()) return found->second;
    QFile file(path);
    if (!file.open(QIODevice::ReadOnly) || file.size() < 1 || file.size() > 64 * 1024 * 1024)
        throw std::runtime_error("Skia 字体文件缺失或大小超限");
    File result{file.readAll(), {}};
    if (result.bytes.size() != file.size()) throw std::runtime_error("Skia 字体文件读取不完整");
    result.sha256 = QCryptographicHash::hash(result.bytes, QCryptographicHash::Sha256).toHex();
    // The budget limits retention, not accepted inputs. Overflow files are
    // still verified normally and may simply be read again by another source.
    if (files_.size() < 64 && bytes_ + result.bytes.size() <= 256 * 1024 * 1024) {
        bytes_ += result.bytes.size();
        files_.emplace(path, result);
    }
    return result;
}
namespace {
double number(const QJsonObject& object, const char* name, double fallback, double low, double high) {
    const auto v = object.value(QLatin1String(name));
    if (v.isUndefined()) return fallback;
    const double n = v.toDouble();
    if (!v.isDouble() || !std::isfinite(n) || n < low || n > high)
        throw std::runtime_error(std::string("Skia 度量参数无效：") + name);
    return n;
}
using Resource = ::subtitle::skia::text::FontResource;
using Instance = ::subtitle::skia::text::FontInstance;

std::shared_ptr<const Resource> shareLiveResource(std::shared_ptr<Resource> candidate, const QByteArray& bytes) {
    constexpr std::size_t maxLiveEntries = 64;
    static std::mutex mutex;
    static std::vector<std::weak_ptr<const Resource>> live;
    std::lock_guard lock(mutex);
    std::erase_if(live, [](const auto& entry) { return entry.expired(); });
    for (const auto& entry : live) {
        auto existing = entry.lock();
        if (existing && existing->sha256 == candidate->sha256 && existing->faceIndex == candidate->faceIndex
            && std::ranges::equal(existing->axes, candidate->axes, [](const auto& a, const auto& b) {
                return a.tag == b.tag && std::bit_cast<std::uint32_t>(a.value) == std::bit_cast<std::uint32_t>(b.value);
            })) return existing;
    }
    candidate->bytes.assign(bytes.begin(), bytes.end());
    if (live.size() < maxLiveEntries) live.emplace_back(candidate);
    return candidate;
}

std::shared_ptr<const Resource> loadFont(const QJsonObject& object, SkiaFontFileSnapshot& snapshot) {
    const auto [bytes, hash] = snapshot.read(object.value("path").toString());
    if (object.contains("sha256") && object.value("sha256").toString().toLatin1() != hash)
        throw std::runtime_error("Skia 字体内容与请求的 SHA-256 不符");
    auto result = std::make_shared<Resource>();
    result->sha256 = hash.toStdString();
    const auto index = number(object, "face_index", 0, 0, 1024);
    if (std::floor(index) != index) throw std::runtime_error("Skia 字体 face index 必须为整数");
    result->faceIndex = int(index);
    if (object.contains("axes") && !object.value("axes").isObject()) throw std::runtime_error("Skia 字体轴必须为对象");
    const auto axes = object.value("axes").toObject();
    for (auto it = axes.begin(); it != axes.end(); ++it) {
        const auto tag = it.key().toLatin1();
        if (tag.size() != 4 || std::any_of(tag.begin(), tag.end(), [](auto c) { return c < 32 || c > 126; }))
            throw std::runtime_error("Skia 字体轴 tag 必须为四个 ASCII 字符");
        std::uint32_t value = 0;
        for (auto c : tag) value = (value << 8) | std::uint8_t(c);
        result->axes.push_back({value, float(number(axes, tag.constData(), 0, -1e6, 1e6))});
    }
    // Each transaction verifies current bytes before consulting live resources.
    return shareLiveResource(std::move(result), bytes);
}
}
QJsonObject skiaCellMetricsJson(const ::subtitle::skia::text::ShapedCell& cell) {
    QJsonArray glyphs;
    for (const auto& g : cell.glyphs) {
        QJsonObject glyph{{"id", int(g.id)}, {"x", g.position.x()}, {"y", g.position.y()},
            {"cluster_start", int(g.clusterStart)}, {"cluster_end", int(g.clusterEnd)}};
        if (cell.selectedFont == -1) glyph.insert("font_index", int(g.fontIndex));
        glyphs.append(glyph);
    }
    QJsonObject out{{"font_identity", QString::fromStdString(cell.fontIdentity)}, {"selected_font", cell.selectedFont},
        {"design_advance", cell.designAdvance}, {"design_left_bearing", cell.designLeftBearing},
        {"design_right_bearing", cell.designRightBearing}, {"advance", cell.advance}, {"ascent", cell.ascent}, {"descent", cell.descent}, {"leading", cell.leading},
        {"ink", QJsonArray{cell.ink.left(), cell.ink.top(), cell.ink.right(), cell.ink.bottom()}},
        {"glyphs", glyphs}, {"outline_available", cell.outlineAvailable}};
    if (cell.selectedFont == -1) {
        QJsonArray runs;
        for (const auto& r : cell.fontRuns) runs.append(QJsonObject{{"byte_start", int(r.byteStart)},
            {"byte_end", int(r.byteEnd)}, {"font_index", int(r.fontIndex)}, {"font_identity", QString::fromStdString(r.identity)}});
        out.insert("font_runs", runs);
    }
    return out;
}
FontResourceTable loadSkiaFontResources(const QJsonObject& table, SkiaFontFileSnapshot* sharedSnapshot) {
    SkiaFontFileSnapshot localSnapshot;
    auto& snapshot = sharedSnapshot ? *sharedSnapshot : localSnapshot;
    FontResourceTable out;
    std::uint64_t total = 0;
    if (table.isEmpty() || table.size() > 32) throw std::runtime_error("Skia 字体表大小无效");
    for (auto it = table.begin(); it != table.end(); ++it) {
        if (!it.value().isObject()) throw std::runtime_error("Skia 字体资源必须为对象");
        auto loaded = loadFont(it.value().toObject(), snapshot);
        total += loaded->bytes.size();
        if (total > 256u * 1024 * 1024) throw std::runtime_error("Skia 字体表超过 256 MiB");
        out.emplace(it.key(), std::move(loaded));
    }
    return out;
}

std::vector<std::shared_ptr<const ::subtitle::skia::text::FontInstance>> skiaRunFonts(
    const QJsonObject& run, const FontResourceTable& resources, SkiaResourceCache* cache) {
    std::vector<std::shared_ptr<const Instance>> fonts;
    if (!run.value("font_ids").isArray()) throw std::runtime_error("Skia 显式字体链必须为数组");
    const auto ids = run.value("font_ids").toArray();
    if (run.contains("mixed_fallback") && !run.value("mixed_fallback").isBool())
        throw std::runtime_error("Skia 混合字体开关必须为布尔值");
    if (run.contains("allow_notdef_fallback") && !run.value("allow_notdef_fallback").isBool())
        throw std::runtime_error("Skia 缺字兜底开关必须为布尔值");
    const auto options = run.value("font_options");
    if (options.isUndefined() == false && (!options.isArray() || options.toArray().size() != ids.size()))
        throw std::runtime_error("Skia 字体链实例参数数量或类型无效");
    if (ids.isEmpty() || ids.size() > 32) throw std::runtime_error("Skia 显式字体链大小无效");
    for (int index = 0; index < ids.size(); ++index) {
        const auto id = ids[index];
        auto instance = run;
        if (options.isArray()) {
            const auto entry = options.toArray()[index];
            if (!entry.isObject()) throw std::runtime_error("Skia 字体链实例参数必须为对象");
            const auto object = entry.toObject();
            for (auto it = object.begin(); it != object.end(); ++it) {
                if (it.key() != "size" && it.key() != "scale_x"
                    && it.key() != "synthetic_bold" && it.key() != "synthetic_italic")
                    throw std::runtime_error("Skia 字体链实例包含未知参数");
                instance.insert(it.key(), it.value());
            }
        }
        const auto found = resources.find(id.toString());
        if (!id.isString() || found == resources.end()) throw std::runtime_error("Skia 度量引用未知字体资源");
        ::subtitle::skia::text::FontSpec spec;
        spec.resource = found->second;
        spec.size = float(number(instance, "size", 48, .1, 2048));
        spec.scaleX = float(number(instance, "scale_x", 1, .1, 8));
        for (const auto* flag : {"synthetic_bold", "synthetic_italic", "rtl"})
            if (instance.contains(flag) && !instance.value(flag).isBool()) throw std::runtime_error("Skia 字体/方向开关必须为布尔值");
        spec.syntheticBold = instance.value("synthetic_bold").toBool();
        spec.syntheticItalic = instance.value("synthetic_italic").toBool();
        fonts.push_back(cache ? cache->font(spec) : std::make_shared<Instance>(spec));
    }
    if (fonts.empty() || fonts.size() > 32) throw std::runtime_error("Skia 显式字体链大小无效");
    return fonts;
}

}
