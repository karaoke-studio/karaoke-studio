#include "shared_frame_ring.h"

#include <QtCore/QCoreApplication>
#include <QtCore/QSharedMemory>
#include <QtCore/QNativeIpcKey>
#include <QtGui/QImage>

#include <algorithm>
#include <cstring>
#include <limits>

namespace krok::subtitle::native::runtime {
namespace {

void writeSlotInt(char *base, int offset, int value) {
    const std::int32_t stored = static_cast<std::int32_t>(value);
    std::memcpy(base + offset, &stored, sizeof(stored));
}

int normalizedSlot(int slotIndex, int slotCount) {
    return ((slotIndex % slotCount) + slotCount) % slotCount;
}

}  // namespace

SharedFrameRingBuffer::SharedFrameRingBuffer() = default;
SharedFrameRingBuffer::~SharedFrameRingBuffer() = default;

int SharedFrameRingBuffer::slotCount() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return ring_.slotCount;
}

QString defaultSharedMemoryKey(int generation) {
    return QStringLiteral("krok_subtitle_renderer_%1_%2")
        .arg(QCoreApplication::applicationPid())
        .arg(generation);
}

int SharedFrameRingBuffer::requiredBytes(int slotCount, std::uint64_t payloadCapacityBytes) {
    constexpr auto maxBytes = std::uint64_t(std::numeric_limits<int>::max());
    constexpr int headerBytes = SharedFrameRing::HeaderBytes;
    if (slotCount <= 0 || payloadCapacityBytes == 0
        || payloadCapacityBytes > maxBytes - headerBytes) {
        return 0;
    }
    const auto slotBytes = payloadCapacityBytes + headerBytes;
    if (slotBytes > maxBytes / std::uint64_t(slotCount)) {
        return 0;
    }
    return static_cast<int>(slotBytes * std::uint64_t(slotCount));
}

bool SharedFrameRingBuffer::ensure(
    const QString &key,
    int ringSlotCount,
    int width,
    int height,
    QString *error,
    std::uint64_t payloadCapacityBytes
) {
    if (width <= 0 || height <= 0 || width > std::numeric_limits<int>::max() / 4) {
        if (error) *error = QStringLiteral("共享帧尺寸无效");
        return false;
    }
    const int safeSlots = std::max(1, ringSlotCount);
    // RGBA8888 每像素恰好四字节，无需分配临时 QImage 探测行步长。
    const int stride = width * 4;
    if (payloadCapacityBytes == 0) {
        payloadCapacityBytes = std::uint64_t(stride) * height;
    }
    const int totalBytes = requiredBytes(safeSlots, payloadCapacityBytes);
    if (totalBytes == 0) {
        if (error) *error = QStringLiteral("共享帧槽容量无效或超出支持范围");
        return false;
    }
    constexpr int headerBytes = SharedFrameRing::HeaderBytes;
    const int slotBytes = totalBytes / safeSlots;
    const int pixelBytes = static_cast<int>(payloadCapacityBytes);

    std::lock_guard<std::mutex> lock(mutex_);
    if (sharedMemory_ != nullptr && sharedMemory_->isAttached()
        && ring_.key == key
        && ring_.slotCount == safeSlots
        && ring_.width == width
        && ring_.height == height
        && ring_.slotBytes == slotBytes
        && ring_.headerBytes == headerBytes
        && sharedMemory_->size() >= totalBytes) {
        return true;
    }
    if (sharedMemory_ != nullptr && sharedMemory_->isAttached()) {
        sharedMemory_->detach();
    }
    // Skia's Unix transport exchanges a serialized native POSIX key. Ordinary
    // keys retain the existing Direct2D/legacy behavior and semaphore identity.
    if (key.startsWith(QStringLiteral("posix:"))) {
        const auto nativeKey = QNativeIpcKey::fromString(key);
        if (nativeKey.isEmpty() || nativeKey.type() != QNativeIpcKey::Type::PosixRealtime) {
            if (error) *error = QStringLiteral("无效的 POSIX 共享内存键");
            return false;
        }
        sharedMemory_ = std::make_unique<QSharedMemory>(nativeKey);
    } else sharedMemory_ = std::make_unique<QSharedMemory>(key);
    bool created = sharedMemory_->create(totalBytes);
    if (!created) {
        // The GUI process ring reader may still hold this key attached, so
        // the named object outlives our detach and create() reports "already
        // exists" (a mode switch re-ensured one key with a different slot
        // count / geometry). Fall back to attach + capacity check instead of
        // failing every subsequent frame.
        const QString createError = sharedMemory_->errorString();
        if (!sharedMemory_->attach()) {
            if (error != nullptr) {
                *error = QStringLiteral("create failed (%1); attach fallback failed (%2)")
                             .arg(createError, sharedMemory_->errorString());
            }
            sharedMemory_.reset();
            return false;
        }
        if (sharedMemory_->size() < totalBytes) {
            if (error != nullptr) {
                *error = QStringLiteral(
                    "existing shared segment %1 is smaller than requested (%2 < %3 bytes)")
                             .arg(key)
                             .arg(sharedMemory_->size())
                             .arg(totalBytes);
            }
            sharedMemory_->detach();
            sharedMemory_.reset();
            return false;
        }
    }
    if (sharedMemory_->size() > std::numeric_limits<int>::max()) {
        if (error) *error = QStringLiteral("共享内存映射容量超出支持范围");
        sharedMemory_->detach();
        sharedMemory_.reset();
        return false;
    }
    const int segmentBytes = static_cast<int>(sharedMemory_->size());
    ring_ = SharedFrameRing{
        key,
        safeSlots,
        width,
        height,
        stride,
        pixelBytes,
        headerBytes,
        slotBytes,
        segmentBytes,
        QStringLiteral("rgba8888"),
    };
    if (created && sharedMemory_->lock()) {
        // Only zero a freshly created segment: a reused segment may be mapped
        // by the GUI reader right now. Reads are pinned to event-validated
        // slot headers, so stale bytes in unwritten slots are never consumed.
        std::memset(sharedMemory_->data(), 0, static_cast<std::size_t>(totalBytes));
        sharedMemory_->unlock();
    }
    return true;
}

bool SharedFrameRingBuffer::writeRgba(
    const std::uint8_t *rgba,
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
) {
    if (rgba == nullptr || width <= 0 || height <= 0
        || width > std::numeric_limits<int>::max() / 4 || stride < width * 4) {
        return false;
    }
    std::lock_guard<std::mutex> lock(mutex_);
    if (sharedMemory_ == nullptr || !sharedMemory_->isAttached() || ring_.slotCount <= 0) {
        return false;
    }
    SharedFrameRing ring = ring_;
    if (width != ring.width || height != ring.height || ring.stride != width * 4) {
        return false;
    }
    const auto rgbaBytes = std::uint64_t(ring.stride) * height;
    if (rgbaBytes > std::uint64_t(ring.payloadCapacityBytes())) {
        return false;
    }
    ring.pixelBytes = static_cast<int>(rgbaBytes);
    const int safeSlot = normalizedSlot(slotIndex, ring.slotCount);
    if (!sharedMemory_->lock()) {
        return false;
    }
    char *base = static_cast<char *>(sharedMemory_->data());
    const int slotOffset = safeSlot * ring.slotBytes;
    char *slot = base + slotOffset;
    writeSlotInt(slot, 0, 1);
    writeSlotInt(slot, 4, generation);
    writeSlotInt(slot, 8, frameIndex);
    writeSlotInt(slot, 12, tMs);
    writeSlotInt(slot, 16, ring.width);
    writeSlotInt(slot, 20, ring.height);
    writeSlotInt(slot, 24, ring.stride);
    writeSlotInt(slot, 28, formatId);
    writeSlotInt(slot, 32, ring.headerBytes);
    writeSlotInt(slot, 36, ring.pixelBytes);
    char *payload = slot + ring.headerBytes;
    if (stride == ring.stride) {
        std::memcpy(payload, rgba, static_cast<std::size_t>(ring.pixelBytes));
    } else {
        for (int y = 0; y < height; ++y) {
            std::memcpy(
                payload + static_cast<std::size_t>(ring.stride) * y,
                rgba + static_cast<std::size_t>(stride) * y,
                static_cast<std::size_t>(width * 4)
            );
        }
    }
    writeSlotInt(slot, 0, 2);
    sharedMemory_->unlock();
    if (ringOut != nullptr) {
        ring.pixelFormat = pixelFormat;
        *ringOut = ring;
    }
    return true;
}

bool SharedFrameRingBuffer::writePremultipliedBgra(
    const std::uint8_t *premultipliedBgra,
    int width,
    int height,
    int stride,
    int generation,
    int frameIndex,
    int tMs,
    int slotIndex,
    SharedFrameRing *ringOut
) {
    if (premultipliedBgra == nullptr || width <= 0 || height <= 0
        || width > std::numeric_limits<int>::max() / 4 || stride < width * 4) {
        return false;
    }
    std::lock_guard<std::mutex> lock(mutex_);
    if (sharedMemory_ == nullptr || !sharedMemory_->isAttached()
        || ring_.slotCount <= 0) {
        return false;
    }
    SharedFrameRing ring = ring_;
    if (width != ring.width || height != ring.height
        || ring.stride != width * 4) {
        return false;
    }
    const auto rgbaBytes = std::uint64_t(ring.stride) * height;
    if (rgbaBytes > std::uint64_t(ring.payloadCapacityBytes())) {
        return false;
    }
    ring.pixelBytes = static_cast<int>(rgbaBytes);
    const int safeSlot = normalizedSlot(slotIndex, ring.slotCount);
    if (!sharedMemory_->lock()) {
        return false;
    }
    char *base = static_cast<char *>(sharedMemory_->data());
    const int slotOffset = safeSlot * ring.slotBytes;
    char *slot = base + slotOffset;
    writeSlotInt(slot, 0, 1);
    writeSlotInt(slot, 4, generation);
    writeSlotInt(slot, 8, frameIndex);
    writeSlotInt(slot, 12, tMs);
    writeSlotInt(slot, 16, width);
    writeSlotInt(slot, 20, height);
    writeSlotInt(slot, 24, ring.stride);
    writeSlotInt(slot, 28, 1);
    writeSlotInt(slot, 32, ring.headerBytes);
    writeSlotInt(slot, 36, ring.pixelBytes);
    QImage premultiplied(
        const_cast<std::uint8_t *>(premultipliedBgra),
        width,
        height,
        stride,
        QImage::Format_ARGB32_Premultiplied
    );
    const QImage straight = premultiplied.convertToFormat(QImage::Format_RGBA8888);
    if (straight.isNull()) {
        sharedMemory_->unlock();
        return false;
    }
    auto *payload = reinterpret_cast<std::uint8_t *>(slot + ring.headerBytes);
    const int rowBytes = width * 4;
    for (int y = 0; y < height; ++y) {
        auto *destination = payload + static_cast<std::size_t>(y) * ring.stride;
        std::memcpy(destination, straight.constScanLine(y), rowBytes);
    }
    writeSlotInt(slot, 0, 2);
    sharedMemory_->unlock();
    if (ringOut != nullptr) {
        ring.pixelFormat = QStringLiteral("rgba8888");
        *ringOut = ring;
    }
    return true;
}

bool SharedFrameRingBuffer::writePayload(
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
) {
    if (payloadData == nullptr || payloadBytes <= 0 || stride <= 0) {
        return false;
    }
    std::lock_guard<std::mutex> lock(mutex_);
    if (sharedMemory_ == nullptr || !sharedMemory_->isAttached() || ring_.slotCount <= 0) {
        return false;
    }
    SharedFrameRing ring = ring_;
    if (width != ring.width || height != ring.height
        || payloadBytes > ring.payloadCapacityBytes()) {
        return false;
    }
    const int safeSlot = normalizedSlot(slotIndex, ring.slotCount);
    if (!sharedMemory_->lock()) {
        return false;
    }
    char *slot = static_cast<char *>(sharedMemory_->data()) + safeSlot * ring.slotBytes;
    writeSlotInt(slot, 0, 1);
    writeSlotInt(slot, 4, generation);
    writeSlotInt(slot, 8, frameIndex);
    writeSlotInt(slot, 12, tMs);
    writeSlotInt(slot, 16, width);
    writeSlotInt(slot, 20, height);
    writeSlotInt(slot, 24, stride);
    writeSlotInt(slot, 28, formatId);
    writeSlotInt(slot, 32, ring.headerBytes);
    writeSlotInt(slot, 36, payloadBytes);
    std::memcpy(slot + ring.headerBytes, payloadData, static_cast<std::size_t>(payloadBytes));
    writeSlotInt(slot, 0, 2);
    sharedMemory_->unlock();
    if (ringOut != nullptr) {
        ring.stride = stride;
        ring.pixelBytes = payloadBytes;
        ring.pixelFormat = pixelFormat;
        *ringOut = ring;
    }
    return true;
}

bool SharedFrameRingBuffer::writeBands(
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
) {
    if (payloadBytes < 0 || (payloadBytes > 0 && payloadData == nullptr)) {
        return false;
    }
    std::lock_guard<std::mutex> lock(mutex_);
    if (sharedMemory_ == nullptr || !sharedMemory_->isAttached()
        || ring_.slotCount <= 0) {
        return false;
    }
    SharedFrameRing ring = ring_;
    if (width != ring.width || height != ring.height || stride != ring.stride
        || payloadBytes > ring.payloadCapacityBytes()) {
        return false;
    }
    const int safeSlot = normalizedSlot(slotIndex, ring.slotCount);
    if (!sharedMemory_->lock()) {
        return false;
    }
    char *base = static_cast<char *>(sharedMemory_->data());
    const int slotOffset = safeSlot * ring.slotBytes;
    char *slot = base + slotOffset;
    writeSlotInt(slot, 0, 1);
    writeSlotInt(slot, 4, generation);
    writeSlotInt(slot, 8, frameIndex);
    writeSlotInt(slot, 12, tMs);
    writeSlotInt(slot, 16, width);
    writeSlotInt(slot, 20, height);
    writeSlotInt(slot, 24, stride);
    writeSlotInt(slot, 28, 3);
    writeSlotInt(slot, 32, ring.headerBytes);
    writeSlotInt(slot, 36, payloadBytes);
    if (payloadBytes > 0) {
        std::memcpy(
            slot + ring.headerBytes,
            payloadData,
            static_cast<std::size_t>(payloadBytes)
        );
    }
    writeSlotInt(slot, 0, 2);
    sharedMemory_->unlock();
    if (ringOut != nullptr) {
        ring.pixelBytes = payloadBytes;
        ring.pixelFormat = QStringLiteral("bgra8888_premultiplied_bands");
        *ringOut = ring;
    }
    return true;
}

}  // namespace krok::subtitle::native::runtime
