#pragma once
#include "../../backends/render_backend.h"
#include "../../runtime/shared_frame_ring.h"
#include "../../runtime/generation_cancellation.h"
#include <QtCore/QJsonObject>
#include "posix_ring_owner.h"
#include <deque>
#include <memory>
#include <utility>
namespace krok::subtitle::native::commands {
class SkiaFrames {
public:
    QString reserveKey(const QString& key) { return posix_.reserve(key); }
    void completeKey(const QString& key) { posix_.complete(key); }
    bool releaseKey(const QString& key, bool force = false) { return posix_.release(key, force); }
    void range(RenderBackend& backend, const QJsonObject& request, runtime::GenerationCancellation& cancellation, const QString& key);
    QJsonObject frame(RenderBackend& backend, const QJsonObject& request);
private:
    // An export alternates two keys so the next range renders while the
    // previous one is still read; both stay mapped instead of being recreated.
    runtime::SharedFrameRingBuffer& ringFor(const QString& key);
    PosixRingOwner posix_; // rings detach before the remaining owned names are removed.
    std::deque<std::pair<QString, std::unique_ptr<runtime::SharedFrameRingBuffer>>> rings_;
};
}
