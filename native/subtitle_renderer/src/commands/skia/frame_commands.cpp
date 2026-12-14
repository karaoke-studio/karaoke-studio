#include "frame_commands.h"
#include "../../backends/skia/skia_backend.h"
#include "../../diagnostics/shared_frame_metadata_json.h"
#include "../../protocol/json_protocol.h"
#include "../../runtime/checksum.h"
#include <QtCore/QJsonArray>
#include <QtCore/QSharedMemory>
#include <QtCore/QNativeIpcKey>
#include <QtGui/QImage>
#include <algorithm>
#include <cmath>
#include <cstring>
#include <mutex>
#include <limits>
#include <vector>

namespace krok::subtitle::native::commands {
namespace {
// Straight RGBA -> BT.709 limited YUVA 4:2:0. Average chroma by coverage:
// overlay applies the block's alpha later, so transparent neighbours must
// contribute no colour to a thin stroke. Luma and alpha stay full resolution.
void rgbaToYuva420(const std::uint8_t* rgba, std::size_t stride, int width, int height, std::uint8_t* out) {
    const std::size_t lumaBytes = std::size_t(width) * height;
    const int chromaWidth = width / 2;
    std::uint8_t* yPlane = out;
    std::uint8_t* uPlane = out + lumaBytes;
    std::uint8_t* vPlane = uPlane + lumaBytes / 4;
    std::uint8_t* aPlane = vPlane + lumaBytes / 4;
    for (int y = 0; y < height; y += 2) {
        const std::uint8_t* rows[2] = {rgba + stride * std::size_t(y), rgba + stride * std::size_t(y + 1)};
        std::uint8_t* yRows[2] = {yPlane + std::size_t(width) * y, yPlane + std::size_t(width) * (y + 1)};
        std::uint8_t* aRows[2] = {aPlane + std::size_t(width) * y, aPlane + std::size_t(width) * (y + 1)};
        std::uint8_t* uRow = uPlane + std::size_t(chromaWidth) * (y / 2);
        std::uint8_t* vRow = vPlane + std::size_t(chromaWidth) * (y / 2);
        bool visible = false;
        for (int r = 0; r < 2 && !visible; ++r)
            for (int x = 0; x < width; ++x)
                if (rows[r][x * 4 + 3]) { visible = true; break; }
        if (!visible) {
            // Fully transparent row pair: black, neutral chroma, zero alpha.
            for (int r = 0; r < 2; ++r) {
                std::memset(yRows[r], 16, std::size_t(width));
                std::memset(aRows[r], 0, std::size_t(width));
            }
            std::memset(uRow, 128, std::size_t(chromaWidth));
            std::memset(vRow, 128, std::size_t(chromaWidth));
            continue;
        }
        for (int r = 0; r < 2; ++r)
            for (int x = 0; x < width; ++x) {
                const std::uint8_t* p = rows[r] + x * 4;
                yRows[r][x] = std::uint8_t(((47 * p[0] + 157 * p[1] + 16 * p[2] + 128) >> 8) + 16);
                aRows[r][x] = p[3];
            }
        for (int cx = 0; cx < chromaWidth; ++cx) {
            int red = 0, green = 0, blue = 0, alpha = 0;
            for (int r = 0; r < 2; ++r)
                for (int dx = 0; dx < 2; ++dx) {
                    const std::uint8_t* p = rows[r] + (cx * 2 + dx) * 4;
                    red += p[0] * p[3];
                    green += p[1] * p[3];
                    blue += p[2] * p[3];
                    alpha += p[3];
                }
            if (alpha == 0) {
                uRow[cx] = vRow[cx] = 128;
                continue;
            }
            const int scale = 256 * alpha;
            const int bias = 128 * scale + scale / 2;
            uRow[cx] = std::uint8_t((bias - 26 * red - 86 * green + 112 * blue) / scale);
            vRow[cx] = std::uint8_t((bias + 112 * red - 102 * green - 10 * blue) / scale);
        }
    }
}
}

void SkiaFrames::range(RenderBackend& backend, const QJsonObject& request, runtime::GenerationCancellation& cancellation, const QString& key) {
    const auto times = request.value("t_ms").toArray();
    const int generation = request.value("generation").toInt();
    const int slotCount = request.value("ring_slots").toInt();
    if (times.empty() || times.size() > 120 || slotCount < times.size() || slotCount > 120 || generation < 1)
        throw BackendError("Skia range requires 1..120 timestamps, unique generation and one retained slot per frame");
    if (key.isEmpty()) throw BackendError("Skia range requires an explicit shared-memory key");
    const auto format = request.value("pixel_format").toString("rgba8888");
    const bool bgra = format == "bgra8888_premultiplied";
    const bool yuva = format == "yuva420p";
    if (!bgra && !yuva && format != "rgba8888") throw BackendError("Unsupported Skia transfer pixel format");
    std::vector<int> timestamps;
    timestamps.reserve(std::size_t(times.size()));
    for (const auto& value : times) {
        const double time = value.toDouble(std::numeric_limits<double>::quiet_NaN());
        if (!value.isDouble() || !std::isfinite(time) || std::floor(time) != time
            || time < -86400000 || time > 86400000)
            throw BackendError("Skia range requires integer timestamps within one day");
        timestamps.push_back(value.toInt());
    }
    const int requestedWorkers = std::clamp(request.value("threads").toInt(1), 1, 16);
    auto& ring = ringFor(key);
    struct Stored {
        runtime::SharedFrameRing metadata;
        const SkiaBackend::SequenceFrame* pending = nullptr;
        double renderMs = 0, readbackMs = 0;
    };
    std::vector<Stored> stored(timestamps.size());
    std::mutex allocation;
    bool allocated = false;
    int allocatedWidth = 0, allocatedHeight = 0;
    // Writes one frame into its own retained slot; safe for distinct indices
    // on several threads.
    const auto write = [&](std::size_t index, const SkiaBackend::SequenceFrame& frame) {
        if (index >= timestamps.size())
            throw BackendError("Skia shared frame index is outside the retained range");
        const int i = int(index);
        if (frame.rgba == nullptr || frame.width <= 0 || frame.height <= 0
            || frame.width > std::numeric_limits<int>::max() / 4
            || frame.stride < std::size_t(frame.width) * 4
            || frame.stride > std::size_t(std::numeric_limits<int>::max()))
            throw BackendError("Skia shared frame has invalid RGBA dimensions or stride");
        if (yuva && (frame.width % 2 || frame.height % 2))
            throw BackendError("YUVA 4:2:0 frames need even dimensions");

        // 每个 range 保持固定槽布局。YUVA 只预留 Y、U、V、A 四个平面的实际容量，
        // RGBA/BGRA 继续使用紧密排列的四字节像素，不改变批次帧数。
        const auto pixelsCount = std::uint64_t(frame.width) * frame.height;
        const auto payloadCapacityBytes = yuva ? pixelsCount / 2 * 5 : pixelsCount * 4;
        const int ringBytes = runtime::SharedFrameRingBuffer::requiredBytes(
            slotCount, payloadCapacityBytes);
        if (ringBytes <= 0 || ringBytes > 256 * 1024 * 1024)
            throw BackendError("Skia 共享内存批次超过 256 MiB，请减少批次帧数");
        {
            std::lock_guard lock(allocation);
            if (!allocated) {
                QString error;
                posix_.create(key, ringBytes);
                if (!ring.ensure(key, slotCount, frame.width, frame.height, &error, payloadCapacityBytes))
                    throw BackendError(error.toStdString());
                allocatedWidth = frame.width;
                allocatedHeight = frame.height;
                allocated = true;
            } else if (frame.width != allocatedWidth || frame.height != allocatedHeight) {
                throw BackendError("Skia shared frame dimensions changed within a range");
            }
        }
        if (yuva) {
            // Converted on the worker that rendered the frame, so the pool shares the cost.
            thread_local std::vector<std::uint8_t> planar;
            planar.resize(static_cast<std::size_t>(payloadCapacityBytes));
            rgbaToYuva420(frame.rgba, frame.stride, frame.width, frame.height, planar.data());
            if (!ring.writePayload(planar.data(), int(planar.size()), frame.width, frame.height, frame.width,
                                   generation, i, timestamps[index], i, &stored[index].metadata, 4, format))
                throw BackendError("Skia shared-memory publication failed");
            stored[index].renderMs = frame.renderMs;
            stored[index].readbackMs = frame.readbackMs;
            return;
        }
        const std::uint8_t* pixels = frame.rgba;
        int stride = int(frame.stride);
        thread_local std::vector<std::uint8_t> premultiplied;
        if (bgra) {
            premultiplied.resize(std::size_t(frame.width) * 4 * frame.height);
            for (int y = 0; y < frame.height; ++y) {
                const auto* source = frame.rgba + frame.stride * std::size_t(y);
                auto* row = premultiplied.data() + std::size_t(frame.width) * 4 * y;
                for (int x = 0; x < frame.width; ++x) {
                    const auto* in = source + x * 4;
                    auto* out = row + x * 4;
                    const int alpha = in[3];
                    out[0] = std::uint8_t((int(in[2]) * alpha + 127) / 255);
                    out[1] = std::uint8_t((int(in[1]) * alpha + 127) / 255);
                    out[2] = std::uint8_t((int(in[0]) * alpha + 127) / 255);
                    out[3] = std::uint8_t(alpha);
                }
            }
            pixels = premultiplied.data();
            stride = frame.width * 4;
        }
        if (!ring.writeRgba(pixels, frame.width, frame.height, stride,
                            generation, i, timestamps[index], i, &stored[index].metadata, bgra ? 2 : 1, format))
            throw BackendError("Skia shared-memory publication failed");
        stored[index].renderMs = frame.renderMs;
        stored[index].readbackMs = frame.readbackMs;
    };
    const auto announce = [&](std::size_t index, int workers) {
        const int i = int(index);
        auto out = protocol::response(true, "frame_ready");
        out.insert("generation", generation);
        out.insert("frame_index", i);
        out.insert("t_ms", timestamps[index]);
        out.insert("origin", "top_left");
        out.insert("alpha_type", bgra ? "premultiplied" : "straight");
        out.insert("color_space", yuva ? "bt709_limited" : "srgb");
        out.insert("render_ms", stored[index].renderMs);
        out.insert("readback_ms", stored[index].readbackMs);
        out.insert("workers", workers);
        diagnostics::appendSharedFrameMetadata(out, stored[index].metadata, i);
        protocol::writeJson(out);
    };
    SkiaBackend::SequenceSink sink;
    sink.memoryPressure = request.value("memory_pressure").toBool();
    if (requestedWorkers == 1) {
        // One thread: write and announce under the cancellation authority, so
        // a cancelled generation never overwrites a slot.
        sink.store = [&](std::size_t index, const SkiaBackend::SequenceFrame& frame) { stored[index].pending = &frame; };
        sink.publish = [&](std::size_t index, int workers) {
            cancellation.publishIfActive(generation, [&] {
                write(index, *stored[index].pending);
                announce(index, workers);
            });
            stored[index].pending = nullptr;
            protocol::emitProgress("skia_render_range", index + 1, timestamps.size());
        };
    } else {
        // Export workers write their own slots; frames are announced in order.
        sink.store = write;
        sink.publish = [&](std::size_t index, int workers) {
            cancellation.publishIfActive(generation, [&] { announce(index, workers); });
            protocol::emitProgress("skia_render_range", index + 1, timestamps.size());
        };
    }
    static_cast<SkiaBackend&>(backend).renderSequence(timestamps, requestedWorkers,
        [&] { return cancellation.cancelled(generation); }, sink);
}
runtime::SharedFrameRingBuffer& SkiaFrames::ringFor(const QString& key) {
    for (auto& entry : rings_)
        if (entry.first == key) return *entry.second;
    if (rings_.size() >= 2) rings_.pop_front();
    rings_.emplace_back(key, std::make_unique<runtime::SharedFrameRingBuffer>());
    return *rings_.back().second;
}
QJsonObject SkiaFrames::frame(RenderBackend& backend, const QJsonObject& request) {
    const int tMs = request.value("t_ms").toInt();
    auto result = backend.renderFrame(tMs);
    const auto& surface = result.surface;
    auto out = protocol::response(true, request.value("cmd") == "render_frame_stats" ? "frame_stats" : "frame_ready");
    out.insert("t_ms", tMs);
    out.insert("width", surface.width);
    out.insert("height", surface.height);
    out.insert("render_ms", result.renderMs);
    out.insert("readback_ms", result.readbackMs);
    out.insert("checksum", QString::number(runtime::bytesChecksum(surface.bytes.data(), surface.bytes.size())));
    if (request.contains("output_path")) {
        const auto path = request.value("output_path").toString();
        QImage image(surface.bytes.data(), surface.width, surface.height, surface.stride, QImage::Format_RGBA8888);
        if (!image.save(path, "PNG")) throw BackendError("Skia PNG output failed");
        out.insert("output_path", path);
    }
    return out;
}
}
