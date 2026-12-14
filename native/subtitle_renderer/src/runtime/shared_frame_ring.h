#pragma once

#include <QtCore/QString>

#include <cstdint>
#include <memory>
#include <mutex>

class QSharedMemory;

namespace krok::subtitle::native::runtime {

struct SharedFrameRing {
    static constexpr int HeaderBytes = 64;

    QString key;
    int slotCount = 0;
    int width = 0;
    int height = 0;
    int stride = 0;
    int pixelBytes = 0;  // 当前帧实际有效数据长度
    int headerBytes = HeaderBytes;
    int slotBytes = 0;
    int totalBytes = 0;
    QString pixelFormat = QStringLiteral("rgba8888");

    // 固定槽容量独立于当前帧实际写入长度，兼容短 payload 和 bands。
    int payloadCapacityBytes() const { return slotBytes - headerBytes; }
};

class SharedFrameRingBuffer {
public:
    SharedFrameRingBuffer();
    ~SharedFrameRingBuffer();

    SharedFrameRingBuffer(const SharedFrameRingBuffer &) = delete;
    SharedFrameRingBuffer &operator=(const SharedFrameRingBuffer &) = delete;

    int slotCount() const;

    // POSIX 共享段创建与 QSharedMemory 分配共用同一套固定槽布局。
    // 容量非法或结果超出 int 可表示范围时返回 0。
    static int requiredBytes(int slotCount, std::uint64_t payloadCapacityBytes);

    // 未指定容量时保持完整 RGBA8888 帧的默认布局。
    bool ensure(
        const QString &key,
        int ringSlotCount,
        int width,
        int height,
        QString *error,
        std::uint64_t payloadCapacityBytes = 0
    );
    bool writeRgba(
        const std::uint8_t *rgba,
        int width,
        int height,
        int stride,
        int generation,
        int frameIndex,
        int tMs,
        int slotIndex,
        SharedFrameRing *ringOut,
        int formatId = 1,
        const QString &pixelFormat = QStringLiteral("rgba8888")
    );
    bool writePremultipliedBgra(
        const std::uint8_t *premultipliedBgra,
        int width,
        int height,
        int stride,
        int generation,
        int frameIndex,
        int tMs,
        int slotIndex,
        SharedFrameRing *ringOut
    );
    // Writes an already packed payload (for example planar YUVA 4:2:0) that
    // fits in one slot; the header records the payload's own stride and size.
    bool writePayload(
        const std::uint8_t *payloadData,
        int payloadBytes,
        int width,
        int height,
        int stride,
        int generation,
        int frameIndex,
        int tMs,
        int slotIndex,
        SharedFrameRing *ringOut,
        int formatId,
        const QString &pixelFormat
    );
    bool writeBands(
        const std::uint8_t *payloadData,
        int payloadBytes,
        int width,
        int height,
        int stride,
        int generation,
        int frameIndex,
        int tMs,
        int slotIndex,
        SharedFrameRing *ringOut
    );

private:
    mutable std::mutex mutex_;
    std::unique_ptr<QSharedMemory> sharedMemory_;
    SharedFrameRing ring_;
};

QString defaultSharedMemoryKey(int generation);

}  // namespace krok::subtitle::native::runtime
