#include "resolved_visualizer.h"
#include "../../model/backend_caps.h"
#include "../../protocol/json_value.h"

#include <QtCore/QCryptographicHash>
#include <QtCore/QFile>
#include <QtCore/QJsonObject>
#include <QtCore/QtEndian>

#include <cmath>
#include <cstring>
#include <map>
#include <mutex>
#include <string>

namespace krok::subtitle::native {
namespace {
using ::subtitle::skia::AudioVisualizer;
using ::subtitle::skia::VisualizerFeatures;
using ::subtitle::skia::VisualizerPreset;
using ::subtitle::skia::VisualizerScheme;
using ::subtitle::skia::VisualizerVariant;

constexpr int kSchema = 1;
constexpr std::uint16_t kFormatVersion = 1;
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
    if (bytes.size() != expected) throw BackendError("Skia 音频可视化特征文件长度不符");
    const char* cursor = data + kHeaderSize + (bands + 1) * 4; // band edges are only informative here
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

VisualizerPreset preset(const QString& value) {
    protocol::requireKnownValue(value, {"led_equalizer", "neon_ring", "audio_tunnel", "particle_halo", "dot_wave",
                                        "hud_radar"}, "音频可视化预设");
    if (value == "neon_ring") return VisualizerPreset::NeonRing;
    if (value == "dot_wave") return VisualizerPreset::DotWave;
    // Known keys whose drawing is not built yet: refuse clearly rather than drawing something else.
    throw BackendError("Skia 音频可视化预设尚未实现");
}

VisualizerVariant variant(VisualizerPreset preset, const QString& value) {
    protocol::requireKnownValue(value, {"default", "circular_bands", "linear_spikes", "linear_bands", "dot_ring"},
                                "音频可视化形态");
    // Each shape belongs to one preset; Python only sends a preset's own shapes.
    const auto owned = [&](VisualizerPreset owner, VisualizerVariant result) {
        if (preset != owner) throw BackendError("Skia 音频可视化形态与预设不符");
        return result;
    };
    if (value == "circular_bands") return owned(VisualizerPreset::NeonRing, VisualizerVariant::CircularBands);
    if (value == "linear_spikes") return owned(VisualizerPreset::NeonRing, VisualizerVariant::LinearSpikes);
    if (value == "linear_bands") return owned(VisualizerPreset::NeonRing, VisualizerVariant::LinearBands);
    if (value == "dot_ring") return owned(VisualizerPreset::DotWave, VisualizerVariant::DotRing);
    return VisualizerVariant::Default;
}

VisualizerScheme scheme(const QString& value) {
    protocol::requireKnownValue(value, {"default", "gold", "emerald", "ruby", "violet", "rose"}, "音频可视化配色");
    if (value == "gold") return VisualizerScheme::Gold;
    if (value == "emerald") return VisualizerScheme::Emerald;
    if (value == "ruby") return VisualizerScheme::Ruby;
    if (value == "violet") return VisualizerScheme::Violet;
    if (value == "rose") return VisualizerScheme::Rose;
    return VisualizerScheme::Default;
}

int integer(const QJsonObject& object, const char* key, int low, int high) {
    const auto value = object.value(QLatin1String(key));
    const double number = value.toDouble(std::nan(""));
    if (!value.isDouble() || !std::isfinite(number) || number != std::floor(number) || number < low || number > high)
        throw BackendError("Skia 音频可视化描述包含无效数值");
    return int(number);
}
} // namespace

std::shared_ptr<const AudioVisualizer> resolveAudioVisualizer(const QJsonValue& value) {
    if (value.isUndefined() || value.isNull()) return nullptr;
    if (!value.isObject()) throw BackendError("Skia 音频可视化描述必须是对象");
    const auto object = value.toObject();
    if (integer(object, "schema", 1, 1000) != kSchema)
        throw BackendError("Skia 音频可视化描述版本不符，请重新构建 sidecar");
    auto result = std::make_shared<AudioVisualizer>();
    result->preset = preset(object.value("preset").toString());
    result->variant = variant(result->preset, object.value("variant").toString("default"));
    result->scheme = scheme(object.value("color_scheme").toString("default"));
    result->background = object.value("show_background").toBool(true);
    const double intensity = object.value("intensity").toDouble(1.0);
    if (!std::isfinite(intensity) || intensity < 0.05 || intensity > 10.0)
        throw BackendError("Skia 音频可视化强度无效");
    result->intensity = float(intensity);
    result->startMs = integer(object, "start_ms", 0, 86'400'000);
    result->endMs = integer(object, "end_ms", 0, 86'400'000);
    if (result->endMs < result->startMs) throw BackendError("Skia 音频可视化时间范围无效");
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
