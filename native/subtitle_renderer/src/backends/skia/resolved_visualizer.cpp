#include "resolved_visualizer.h"
#include "../../model/backend_caps.h"
#include "../../protocol/json_value.h"

#include "include/core/SkImageInfo.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkPixmap.h"

#include <QtCore/QCryptographicHash>
#include <QtCore/QDateTime>
#include <QtCore/QFile>
#include <QtCore/QFileInfo>
#include <QtCore/QJsonArray>
#include <QtCore/QJsonObject>
#include <QtCore/QtEndian>
#include <QtGui/QImage>
#include <QtGui/QImageReader>

#include <algorithm>
#include <cmath>
#include <cstring>
#include <initializer_list>
#include <map>
#include <mutex>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

namespace krok::subtitle::native {
namespace {
using ::subtitle::skia::AudioVisualizer;
using ::subtitle::skia::SongInfo;
using ::subtitle::skia::VisualizerElements;
using ::subtitle::skia::VisualizerFeatures;
using ::subtitle::skia::VisualizerPreset;
using ::subtitle::skia::VisualizerScheme;
using ::subtitle::skia::VisualizerVariant;

constexpr int kSchema = 1;
constexpr std::uint16_t kFormatVersion = 4;
constexpr qsizetype kHeaderSize = 36; // <4sHHIIIHHIff>
constexpr qint64 kMaxFileBytes = qint64(1) << 31;

template <typename T> T readLe(const char* data) {
    T value;
    std::memcpy(&value, data, sizeof(T));
    return qFromLittleEndian(value);
}

double readDouble(const char* data) {
    const auto bits = readLe<std::uint64_t>(data);
    double value;
    std::memcpy(&value, &bits, sizeof(value));
    return value;
}

std::shared_ptr<const VisualizerFeatures> decodeFeatures(const QByteArray& bytes) {
    if (bytes.size() < kHeaderSize || std::memcmp(bytes.constData(), "LKVZ", 4) != 0)
        throw BackendError("Skia 音频可视化特征文件无效");
    const char* data = bytes.constData();
    if (readLe<std::uint16_t>(data + 4) != kFormatVersion)
        throw BackendError("Skia 音频可视化特征文件版本不符，请重新分析音频");
    auto features = std::make_shared<VisualizerFeatures>();
    features->rate = int(readLe<std::uint32_t>(data + 8));
    features->frames = int(readLe<std::uint32_t>(data + 16));
    features->bands = int(readLe<std::uint16_t>(data + 20));
    features->points = int(readLe<std::uint16_t>(data + 22));
    features->durationMs = int(readLe<std::uint32_t>(data + 24));
    if (features->rate < 1 || features->rate > 1000 || features->frames < 1 || features->frames > 100'000'000
        || features->bands < 1 || features->bands > 1024 || features->points > 4096)
        throw BackendError("Skia 音频可视化特征文件头无效");
    const qint64 frames = features->frames, bands = features->bands, points = features->points;
    const qint64 expected = kHeaderSize + (bands + 1) * 4 + frames * bands * 2 + frames * 2 * 5 + frames * 8
        + frames * points * 2;
    constexpr qint64 kSpectrumHeader = 12;
    qint64 spectrumAt = expected;
    for (auto* spectrum : {&features->spectrum, &features->snap}) {
        if (bytes.size() < spectrumAt + kSpectrumHeader) throw BackendError("Skia 音频可视化特征文件长度不符");
        spectrum->rate = int(readLe<std::uint32_t>(data + spectrumAt));
        const qint64 rows = readLe<std::uint32_t>(data + spectrumAt + 4), bins = readLe<std::uint32_t>(data + spectrumAt + 8);
        if (spectrum->rate < 1 || spectrum->rate > 1000 || rows < 1 || rows > 100'000'000 || bins < 2 || bins > 4096)
            throw BackendError("Skia 音频可视化特征文件头无效");
        spectrum->frames = int(rows);
        spectrum->hz.resize(std::size_t(bins));
        spectrum->peaks.resize(std::size_t(bins));
        spectrumAt += kSpectrumHeader + bins * 8 + rows * bins * 2;
    }
    const qint64 beatsAt = spectrumAt + frames * 2 * 2;
    if (bytes.size() < beatsAt + 4) throw BackendError("Skia 音频可视化特征文件长度不符");
    const qint64 beats = readLe<std::uint32_t>(data + beatsAt);
    if (bytes.size() != beatsAt + 4 + beats * 12) throw BackendError("Skia 音频可视化特征文件长度不符");
    const auto edge = [data](qint64 index) {
        const auto bits = readLe<std::uint32_t>(data + kHeaderSize + index * 4);
        float value;
        std::memcpy(&value, &bits, sizeof(value));
        return value;
    };
    features->lowHz = edge(0);
    features->highHz = edge(bands);
    if (!(features->lowHz > 0.f && features->highHz > features->lowHz && features->highHz < 1e6f))
        throw BackendError("Skia 音频可视化特征文件包含无效数值");
    const char* cursor = data + kHeaderSize + (bands + 1) * 4;
    const auto unit = [&cursor](std::vector<float>& out, qint64 count) {
        out.resize(std::size_t(count));
        for (qint64 index = 0; index < count; ++index, cursor += 2)
            out[std::size_t(index)] = float(readLe<std::uint16_t>(cursor)) / 65535.f;
    };
    unit(features->bandValues, frames * bands);
    unit(features->level, frames);
    unit(features->low, frames);
    unit(features->high, frames);
    unit(features->beat, frames);
    unit(features->pulse, frames);
    features->levelIntegral.resize(std::size_t(frames));
    for (qint64 index = 0; index < frames; ++index, cursor += 8) {
        const double value = readDouble(cursor);
        if (!std::isfinite(value)) throw BackendError("Skia 音频可视化特征文件包含无效数值");
        features->levelIntegral[std::size_t(index)] = value;
    }
    features->waveform.resize(std::size_t(frames * points));
    for (qint64 index = 0; index < frames * points; ++index, cursor += 2)
        features->waveform[std::size_t(index)] = float(readLe<std::int16_t>(cursor)) / 32767.f;
    for (auto* spectrum : {&features->spectrum, &features->snap}) {
        cursor += kSpectrumHeader;
        for (auto* values : {&spectrum->hz, &spectrum->peaks}) {
            for (float& value : *values) {
                const auto bits = readLe<std::uint32_t>(cursor);
                std::memcpy(&value, &bits, sizeof(value));
                cursor += 4;
                if (!std::isfinite(value)) throw BackendError("Skia 音频可视化特征文件包含无效数值");
            }
        }
        if (!std::is_sorted(spectrum->hz.begin(), spectrum->hz.end()))
            throw BackendError("Skia 音频可视化特征文件包含无效数值");
        unit(spectrum->values, qint64(spectrum->frames) * qint64(spectrum->hz.size()));
    }
    unit(features->amplitude, frames);
    unit(features->energy, frames);
    cursor += 4;
    features->beats.resize(std::size_t(beats));
    float previous = 0.f;
    for (auto& beat : features->beats) {
        float values[3];
        for (float& value : values) {
            const auto bits = readLe<std::uint32_t>(cursor);
            std::memcpy(&value, &bits, sizeof(value));
            cursor += 4;
        }
        if (!(values[0] >= previous && values[0] <= 1e7f) || !(values[1] >= 0.f && values[1] <= 1.f))
            throw BackendError("Skia 音频可视化特征文件包含无效数值");
        previous = values[0];
        beat = {values[0], values[1], values[2] > .5f};
    }
    return features;
}

// Preview reconfigures on every edit: decoded features are shared by content digest.
std::shared_ptr<const VisualizerFeatures> loadFeatures(const QString& path, const QByteArray& sha256) {
    static std::mutex mutex;
    static std::map<QByteArray, std::weak_ptr<const VisualizerFeatures>> cache;
    {
        std::lock_guard lock(mutex);
        if (const auto found = cache.find(sha256); found != cache.end())
            if (auto alive = found->second.lock()) return alive;
    }
    QFile file(path);
    if (!file.open(QIODevice::ReadOnly)) throw BackendError("Skia 无法读取音频可视化特征文件");
    if (file.size() > kMaxFileBytes) throw BackendError("Skia 音频可视化特征文件过大");
    const QByteArray bytes = file.readAll();
    if (QCryptographicHash::hash(bytes, QCryptographicHash::Sha256).toHex() != sha256)
        throw BackendError("Skia 音频可视化特征文件内容已改变，请重新准备");
    auto features = decodeFeatures(bytes);
    std::lock_guard lock(mutex);
    std::erase_if(cache, [](const auto& entry) { return entry.second.expired(); });
    cache[sha256] = features;
    return features;
}

// The cover is drawn at most about 600 px wide even in 4K; decoding larger is wasted memory.
constexpr int kCoverMaxSide = 1024;
constexpr int kCoverMaxSourceSide = 16384;

sk_sp<SkImage> decodeArtwork(const QString& path, bool cover) {
    const char* failure = cover ? "Skia 无法读取音频可视化封面图片" : "Skia 无法读取可视化图层图片";
    QImageReader reader(path);
    reader.setAutoTransform(true);
    const QSize size = reader.size();
    if (size.isValid() && (size.width() > kCoverMaxSourceSide || size.height() > kCoverMaxSourceSide))
        throw BackendError(cover ? "Skia 音频可视化封面图片过大" : "Skia 可视化图层图片过大");
    QImage image = reader.read();
    if (image.isNull()) throw BackendError(failure);
    if (cover && std::max(image.width(), image.height()) > kCoverMaxSide)
        image = image.scaled(kCoverMaxSide, kCoverMaxSide, Qt::KeepAspectRatio, Qt::SmoothTransformation);
    image = image.convertToFormat(QImage::Format_ARGB32_Premultiplied);
    // Format_ARGB32_Premultiplied is native-endian 0xAARRGGBB, i.e. BGRA bytes.
    static_assert(Q_BYTE_ORDER == Q_LITTLE_ENDIAN, "the cover copy assumes little-endian ARGB32");
    const auto info = SkImageInfo::Make(image.width(), image.height(), kBGRA_8888_SkColorType, kPremul_SkAlphaType);
    auto result = SkImages::RasterFromPixmapCopy(SkPixmap(info, image.constBits(), std::size_t(image.bytesPerLine())));
    if (!result) throw BackendError(failure);
    return result;
}

// Reuse decoded images across edits. A full-frame overlay must retain its source resolution.
sk_sp<SkImage> loadArtwork(const QString& path, bool cover) {
    const QFileInfo info(path);
    if (!info.isFile()) throw BackendError(cover ? "Skia 无法读取音频可视化封面图片" : "Skia 无法读取可视化图层图片");
    using Key = std::tuple<QString, qint64, qint64, bool>;
    const Key key{info.absoluteFilePath(), info.lastModified().toMSecsSinceEpoch(), info.size(), cover};
    static std::mutex mutex;
    static std::map<Key, sk_sp<SkImage>> cache;
    {
        std::lock_guard lock(mutex);
        if (const auto found = cache.find(key); found != cache.end()) return found->second;
    }
    auto image = decodeArtwork(path, cover);
    std::lock_guard lock(mutex);
    constexpr qint64 budget = 128 * 1024 * 1024;
    const qint64 bytes = qint64(image->width()) * image->height() * 4;
    if (bytes <= budget) {
        qint64 used = 0;
        for (const auto& [_, item] : cache) used += qint64(item->width()) * item->height() * 4;
        if (cache.size() >= 64 || used + bytes > budget) cache.clear();
        cache[key] = image;
    }
    return image;
}

VisualizerPreset preset(const QString& value) {
    protocol::requireKnownValue(value, {"led_equalizer", "neon_ring", "audio_tunnel", "particle_halo", "dot_wave",
                                        "hud_radar", "twin_wave", "bar_ring", "star_clock", "beat_cookie", "elements"}, "音频可视化预设");
    if (value == "elements") return VisualizerPreset::Elements;
    if (value == "neon_ring") return VisualizerPreset::NeonRing;
    if (value == "dot_wave") return VisualizerPreset::DotWave;
    if (value == "led_equalizer") return VisualizerPreset::LedEqualizer;
    if (value == "particle_halo") return VisualizerPreset::ParticleHalo;
    if (value == "audio_tunnel") return VisualizerPreset::AudioTunnel;
    if (value == "hud_radar") return VisualizerPreset::HudRadar;
    if (value == "twin_wave") return VisualizerPreset::TwinWave;
    if (value == "bar_ring") return VisualizerPreset::BarRing;
    if (value == "star_clock") return VisualizerPreset::StarClock;
    if (value == "beat_cookie") return VisualizerPreset::BeatCookie;
    // Known keys whose drawing is not built yet: refuse clearly rather than drawing something else.
    throw BackendError("Skia 音频可视化预设尚未实现");
}

VisualizerVariant variant(VisualizerPreset preset, const QString& value) {
    protocol::requireKnownValue(value, {"default", "circular_bands", "linear_spikes", "linear_bands", "dot_ring",
                                        "led_mirror", "vortex", "hexagon", "sweep", "fine_lines", "mountain",
                                        "particle_stream", "radial_lines", "radial_segments", "swirl", "pulse",
                                        "on_beat", "brass"},
                                "音频可视化形态");
    // Each shape belongs to one preset; Python only sends a preset's own shapes.
    const auto owned = [&](VisualizerPreset owner, VisualizerVariant result) {
        if (preset != owner) throw BackendError("Skia 音频可视化形态与预设不符");
        return result;
    };
    if (value == "circular_bands") return owned(VisualizerPreset::NeonRing, VisualizerVariant::CircularBands);
    if (value == "linear_spikes") return owned(VisualizerPreset::NeonRing, VisualizerVariant::LinearSpikes);
    if (value == "linear_bands") return owned(VisualizerPreset::NeonRing, VisualizerVariant::LinearBands);
    if (value == "pulse") { // every other preset has one of its own; the twin wave has none
        if (preset == VisualizerPreset::TwinWave) throw BackendError("Skia 音频可视化形态与预设不符");
        return VisualizerVariant::Pulse;
    }
    if (value == "dot_ring") return owned(VisualizerPreset::DotWave, VisualizerVariant::DotRing);
    if (value == "swirl") return owned(VisualizerPreset::DotWave, VisualizerVariant::Swirl);
    // "led_mirror" was an early LED shape; projects that saved it get the default bars.
    if (value == "led_mirror") return owned(VisualizerPreset::LedEqualizer, VisualizerVariant::Default);
    if (value == "fine_lines") return owned(VisualizerPreset::LedEqualizer, VisualizerVariant::FineLines);
    if (value == "mountain") return owned(VisualizerPreset::LedEqualizer, VisualizerVariant::Mountain);
    if (value == "particle_stream") return owned(VisualizerPreset::LedEqualizer, VisualizerVariant::ParticleStream);
    if (value == "radial_lines") return owned(VisualizerPreset::LedEqualizer, VisualizerVariant::RadialLines);
    if (value == "radial_segments") return owned(VisualizerPreset::LedEqualizer, VisualizerVariant::RadialSegments);
    if (value == "vortex") return owned(VisualizerPreset::ParticleHalo, VisualizerVariant::Vortex);
    if (value == "on_beat") return owned(VisualizerPreset::AudioTunnel, VisualizerVariant::OnBeat);
    if (value == "hexagon") return owned(VisualizerPreset::AudioTunnel, VisualizerVariant::Hexagon);
    if (value == "brass") return owned(VisualizerPreset::StarClock, VisualizerVariant::Brass);
    if (value == "sweep") return owned(VisualizerPreset::HudRadar, VisualizerVariant::Sweep);
    return VisualizerVariant::Default;
}

VisualizerScheme scheme(const QString& value) {
    protocol::requireKnownValue(value, {"default", "gold", "emerald", "ruby", "violet", "rose", "custom"}, "音频可视化配色");
    if (value == "gold") return VisualizerScheme::Gold;
    if (value == "emerald") return VisualizerScheme::Emerald;
    if (value == "ruby") return VisualizerScheme::Ruby;
    if (value == "violet") return VisualizerScheme::Violet;
    if (value == "rose") return VisualizerScheme::Rose;
    if (value == "custom") return VisualizerScheme::Custom;
    return VisualizerScheme::Default;
}

int integer(const QJsonObject& object, const char* key, int low, int high) {
    const auto value = object.value(QLatin1String(key));
    const double number = value.toDouble(std::nan(""));
    if (!value.isDouble() || !std::isfinite(number) || number != std::floor(number) || number < low || number > high)
        throw BackendError("Skia 音频可视化描述包含无效数值");
    return int(number);
}
float decimal(const QJsonObject& object, const char* key, double fallback, double low, double high) {
    const auto value = object.value(QLatin1String(key));
    if (value.isUndefined()) return float(fallback);
    const double number = value.toDouble(std::nan(""));
    if (!std::isfinite(number) || number < low || number > high) throw BackendError("Skia 音频可视化描述包含无效数值");
    return float(number);
}

SkColor4f color(const QJsonValue& value) {
    const auto text = value.toString();
    bool valid = false;
    const uint rgb = text.size() == 7 && text.startsWith('#') ? text.mid(1).toUInt(&valid, 16) : 0u;
    if (!valid) throw BackendError("Skia 音频可视化自定义颜色无效");
    return SkColor4f::FromColor(SkColorSetRGB((rgb >> 16) & 255u, (rgb >> 8) & 255u, rgb & 255u));
}

// The value's place in `known`, whose order is the order of the enum.
template <typename Enum>
Enum choice(const QJsonObject& object, const char* key, std::initializer_list<const char*> known, const char* what) {
    const auto value = object.value(QLatin1String(key)).toString();
    int index = 0;
    for (const char* name : known) {
        if (value == QLatin1String(name)) return Enum(index);
        ++index;
    }
    protocol::rejectUnknownValue(value, what);
}

::subtitle::skia::ElementBox elementBox(const QJsonObject& object) {
    return {decimal(object, "x", .5, -4.0, 4.0), decimal(object, "y", .5, -4.0, 4.0),
            decimal(object, "width", .4, .001, 4.0), decimal(object, "height", .1, .001, 4.0)};
}

std::shared_ptr<const VisualizerElements> visualizerElements(const QJsonObject& object) {
    using namespace ::subtitle::skia;
    auto result = std::make_shared<VisualizerElements>();
    if (object.contains("spectrum")) {
        const auto from = object.value("spectrum").toObject();
        SpectrumElement spectrum;
        spectrum.box = elementBox(from);
        spectrum.rotation = decimal(from, "rotation", 0.0, -360.0, 360.0);
        spectrum.shape = choice<SpectrumElement::Shape>(from, "shape", {"pill", "bar", "segment", "dot", "line", "area"},
                                                        "频谱图形");
        spectrum.layout = choice<SpectrumElement::Layout>(from, "layout", {"line", "arch", "ring"}, "频谱排法");
        spectrum.direction = choice<SpectrumElement::Direction>(from, "direction", {"both", "out", "in"}, "频谱朝向");
        spectrum.count = integer(from, "count", 2, 1000);
        spectrum.thickness = decimal(from, "thickness", .5, .001, 1.0);
        spectrum.taper = decimal(from, "taper", 0.0, 0.0, 1.0);
        spectrum.gain = decimal(from, "gain", 1.0, 0.0, 100.0);
        spectrum.minimum = decimal(from, "minimum", 0.0, 0.0, 1.0);
        spectrum.bass = choice<SpectrumElement::Bass>(from, "bass", {"center", "left", "right"}, "频谱低音位置");
        spectrum.lowHz = decimal(from, "low_hz", 40.0, 1.0, 96000.0);
        spectrum.highHz = decimal(from, "high_hz", 12000.0, 1.0, 96000.0);
        if (spectrum.highHz <= spectrum.lowHz) throw BackendError("Skia 音频可视化描述包含无效数值");
        spectrum.smoothing = decimal(from, "smoothing", .5, 0.0, 1.0);
        spectrum.paint = choice<SpectrumElement::Paint>(from, "paint", {"solid", "along", "tall"}, "频谱上色方式");
        spectrum.a = color(from.value("color_a"));
        spectrum.b = color(from.value("color_b"));
        spectrum.opacity = decimal(from, "opacity", 1.0, 0.0, 1.0);
        spectrum.glow = decimal(from, "glow", 0.0, 0.0, 1.0);
        spectrum.outline = decimal(from, "outline", 0.0, 0.0, 1.0);
        spectrum.outlineColor = color(from.value("outline_color"));
        result->spectrum = spectrum;
    }
    if (object.contains("progress")) {
        const auto from = object.value("progress").toObject();
        ProgressElement progress;
        progress.box = elementBox(from);
        progress.marker = choice<ProgressElement::Marker>(
            from, "marker", {"flower", "dot", "diamond", "bar", "heart", "star", "none"}, "进度条标记");
        progress.time = choice<ProgressElement::Time>(from, "time", {"total", "remaining", "none"}, "进度条时间");
        progress.thickness = decimal(from, "thickness", .3, 0.0, 1.0);
        progress.played = color(from.value("color_played"));
        progress.rest = color(from.value("color_rest"));
        progress.opacity = decimal(from, "opacity", 1.0, 0.0, 1.0);
        progress.controls = from.value("controls").toBool(false);
        result->progress = progress;
    }
    if (object.contains("cover")) {
        const auto from = object.value("cover").toObject();
        CoverElement cover;
        cover.box = elementBox(from);
        cover.shape = choice<CoverElement::Shape>(
            from, "shape", {"circle", "rounded", "square", "sleeve", "vinyl", "cassette", "print",
                            "reel", "radio", "pocket", "arcade", "film", "fan", "disc"}, "封面外形");
        cover.spin = from.value("spin").toBool(false);
        cover.border = decimal(from, "border", 0.0, 0.0, 1.0);
        cover.borderColor = color(from.value("border_color"));
        cover.opacity = decimal(from, "opacity", 1.0, 0.0, 1.0);
        cover.brightness = decimal(from, "brightness", 1.0, 0.0, 2.0);
        cover.shadowStrength = decimal(from, "shadow_strength", 0.0, 0.0, 1.0);
        cover.shadowBlur = decimal(from, "shadow_blur", 25.0, 0.0, 100.0);
        cover.shadowOffset = decimal(from, "shadow_offset", 8.0, 0.0, 100.0);
        result->cover = cover;
    }
    if (object.contains("title")) {
        const auto from = object.value("title").toObject();
        TitleElement title;
        title.box = elementBox(from);
        title.align = choice<TitleElement::Align>(from, "align", {"left", "center", "right"}, "歌名对齐方式");
        title.color = color(from.value("color"));
        title.opacity = decimal(from, "opacity", 1.0, 0.0, 1.0);
        result->title = title;
    }
    for (const auto& value : object.value("layers").toArray()) {
        const auto from = value.toObject();
        VisualizerLayer layer;
        layer.kind = choice<VisualizerLayer::Kind>(from, "kind", {"cover", "title", "progress", "spectrum", "image"},
                                                   "可视化图层");
        for (const auto& window : from.value("windows").toArray()) {
            const auto times = window.toObject();
            const int start = integer(times, "start_ms", 0, 86'400'000);
            layer.windows.push_back({start, integer(times, "end_ms", start + 1, 86'400'000),
                                     integer(times, "fade_in_ms", 0, 10'000), integer(times, "fade_out_ms", 0, 10'000)});
        }
        if (layer.kind == VisualizerLayer::Kind::Image && !layer.windows.empty()) {
            auto& picture = layer.picture.emplace();
            picture.box = elementBox(from);
            picture.rotation = decimal(from, "rotation", 0., -180., 180.);
            picture.opacity = decimal(from, "opacity", 1., 0., 1.);
            picture.brightness = decimal(from, "brightness", 1., 0., 2.);
            picture.shadowStrength = decimal(from, "shadow_strength", 0., 0., 1.);
            picture.shadowBlur = decimal(from, "shadow_blur", 25., 0., 100.);
            picture.shadowOffset = decimal(from, "shadow_offset", 8., 0., 100.);
            picture.image = loadArtwork(from.value("path").toString(), false);
        }
        result->layers.push_back(std::move(layer));
    }
    return result;
}

// Python names the fonts and splits the words into cells; the outlines are kept at one size.
std::shared_ptr<const SongInfo> songInfo(const QJsonObject& object, scene::SkiaFontFileSnapshot& fontFiles) {
    auto result = std::make_shared<SongInfo>();
    result->offsetY = decimal(object, "offset_y", 0.0, -2.0, 2.0);
    result->scale = decimal(object, "scale", 1.0, .05, 10.0);
    const auto resources = scene::loadSkiaFontResources(object.value("fonts").toObject(), &fontFiles);
    std::vector<std::vector<std::shared_ptr<const ::subtitle::skia::text::FontInstance>>> runs;
    std::vector<bool> mixed;
    for (const auto& value : object.value("runs").toArray()) {
        const auto run = value.toObject();
        if (run.value("size").toDouble() != double(SongInfo::kEm)) throw BackendError("Skia 歌曲信息字号无效");
        runs.push_back(scene::skiaRunFonts(run, resources));
        mixed.push_back(run.value("mixed_fallback").toBool());
    }
    const auto words = [&](const QJsonValue& cells) {
        SongInfo::Text text;
        SkPathBuilder path;
        if (cells.toArray().size() > 512) throw BackendError("Skia 歌曲信息文字过长");
        for (const auto& value : cells.toArray()) {
            const auto cell = value.toObject();
            const int run = integer(cell, "run", 0, int(runs.size()) - 1);
            // A letter no font has shows as a box; it must not cost the whole picture.
            const auto shaped = ::subtitle::skia::text::shapeCell(cell.value("text").toString().toStdString(),
                                                                  runs[std::size_t(run)], "und", false,
                                                                  mixed[std::size_t(run)], true);
            path.addPath(shaped.outline.makeTransform(SkMatrix::Translate(text.width, 0.f)));
            text.width += shaped.advance;
        }
        text.path = path.detach();
        return text;
    };
    result->title = words(object.value("title"));
    result->artist = words(object.value("artist"));
    const auto clock = object.value("clock").toArray();
    if (clock.size() != qsizetype(result->clock.size())) throw BackendError("Skia 歌曲信息缺少时间数字");
    for (qsizetype index = 0; index < clock.size(); ++index)
        result->clock[std::size_t(index)] = words(QJsonArray{clock.at(index)});
    return result;
}
} // namespace

std::shared_ptr<const AudioVisualizer> resolveAudioVisualizer(const QJsonValue& value,
                                                              scene::SkiaFontFileSnapshot& fontFiles) {
    if (value.isUndefined() || value.isNull()) return nullptr;
    if (!value.isObject()) throw BackendError("Skia 音频可视化描述必须是对象");
    const auto object = value.toObject();
    if (integer(object, "schema", 1, 1000) != kSchema)
        throw BackendError("Skia 音频可视化描述版本不符，请重新构建 sidecar");
    auto result = std::make_shared<AudioVisualizer>();
    result->preset = preset(object.value("preset").toString());
    if (result->preset == VisualizerPreset::Elements)
        result->elements = visualizerElements(object.value("elements").toObject());
    else
        result->variant = variant(result->preset, object.value("variant").toString("default"));
    result->scheme = scheme(object.value("color_scheme").toString("default"));
    if (result->scheme == VisualizerScheme::Custom) {
        const auto colors = object.value("custom_colors").toArray();
        if (colors.size() != 3) throw BackendError("Skia 音频可视化自定义颜色无效");
        result->custom = {color(colors.at(0)), color(colors.at(1)), color(colors.at(2))};
    }
    result->offsetX = decimal(object, "offset_x", 0.0, -2.0, 2.0);
    result->offsetY = decimal(object, "offset_y", 0.0, -2.0, 2.0);
    result->scale = decimal(object, "scale", 1.0, .05, 10.0);
    result->rotation = decimal(object, "rotation", 0.0, -360.0, 360.0);
    result->mirror = object.value("mirror").toBool(false);
    result->flip = object.value("flip").toBool(false);
    result->decor = object.value("show_decor").toBool(true);
    result->background = object.value("show_background").toBool(true);
    result->progress = object.value("show_progress").toBool(true);
    if (const auto cover = object.value("cover_image").toString(); !cover.isEmpty()) result->cover = loadArtwork(cover, true);
    if (object.contains("song_info")) {
        const auto described = object.value("song_info").toObject();
        auto info = std::make_shared<SongInfo>(*songInfo(described, fontFiles));
        info->progress = std::exchange(result->progress, false);
        if (described.value("cover").toBool()) info->cover = std::exchange(result->cover, nullptr);
        result->info = std::move(info);
    }
    const double intensity = object.value("intensity").toDouble(1.0);
    if (!std::isfinite(intensity) || intensity < 0.05 || intensity > 10.0)
        throw BackendError("Skia 音频可视化强度无效");
    result->intensity = float(intensity);
    if (object.contains("beat_division")) result->beatDivision = integer(object, "beat_division", 1, 4);
    result->startMs = integer(object, "start_ms", 0, 86'400'000);
    result->endMs = integer(object, "end_ms", 0, 86'400'000);
    if (result->endMs < result->startMs) throw BackendError("Skia 音频可视化时间范围无效");
    if (object.contains("background_motion")) {
        const auto from = object.value("background_motion").toObject();
        auto& motion = result->motion;
        using Motion = ::subtitle::skia::BackgroundMotion;
        if (from.value("kind").toString() == "hanami") {
            // The original combined effect included both the branch and petals.
            motion.kind = Motion::Kind::Sakura;
            motion.scenery = Motion::Scenery::Hanami;
        } else {
            motion.kind = choice<Motion::Kind>(from, "kind", {"none", "sakura", "snow", "fireflies", "maple",
                "rain", "meteors", "lanterns", "bokeh", "aurora"}, "背景动效");
        }
        if (from.contains("scenery"))
            motion.scenery = choice<Motion::Scenery>(from, "scenery",
                {"none", "hanami", "wetland", "autumn", "alpine", "sunset", "city", "cosmos", "ink",
                 "synth", "ocean", "washi", "paper"}, "背景风格");
        motion.startMs = integer(from, "start_ms", 0, 86'400'000);
        motion.endMs = integer(from, "end_ms", motion.startMs, 86'400'000);
        motion.density = decimal(from, "density", 1., .1, 3.);
        motion.speed = decimal(from, "speed", 1., .1, 3.);
        motion.landscape = from.value("landscape").toBool();
        if (!object.contains("features") && result->preset == VisualizerPreset::Elements
            && object.value("elements").isObject() && object.value("elements").toObject().isEmpty())
            return result;
    }
    const auto features = object.value("features").toObject();
    const auto path = features.value("path").toString();
    const auto digest = features.value("sha256").toString().toLatin1().toLower();
    if (path.isEmpty() || digest.size() != 64) throw BackendError("Skia 音频可视化缺少特征文件");
    result->features = loadFeatures(path, digest);
    if (result->features->frames != integer(features, "frames", 1, 100'000'000)
        || result->features->bands != integer(features, "bands", 1, 1024)
        || result->features->rate != integer(features, "rate", 1, 1000))
        throw BackendError("Skia 音频可视化特征文件与描述不一致");
    return result;
}
} // namespace krok::subtitle::native
