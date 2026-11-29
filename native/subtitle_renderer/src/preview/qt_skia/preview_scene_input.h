#pragma once

#include <QtCore/QByteArray>
#include <QtCore/QString>
#include <memory>
#include "include/private/chromium/GrDeferredDisplayList.h"

namespace subtitle::skia { class PreparedScene; }
namespace subtitle::skia { struct ResolvedSubtitleInput; }
namespace krok::subtitle::native::scene { class SkiaResourceCache; }
namespace krok::subtitle::native::scene { class SkiaSceneState; }
namespace krok::subtitle::preview {
struct PreviewRecordedFrame;
struct PreviewSceneResult {
    std::shared_ptr<const ::subtitle::skia::PreparedScene> scene;
    QString error;
    std::shared_ptr<PreviewRecordedFrame> recording;
    int recordedTimeMs = 0;
};

// An unplayed list owns CPU recording proxies only. The render owner consumes
// its list before replay, so no GUI/future result retains instantiated GPU tasks.
struct PreviewRecordedFrame {
    sk_sp<const GrDeferredDisplayList> commands;
};
std::shared_ptr<PreviewRecordedFrame> recordPreviewFrame(
    std::shared_ptr<const ::subtitle::skia::ResolvedSubtitleInput>,
    const GrSurfaceCharacterization&, int timeMs);

PreviewSceneResult preparePreviewScene(const QByteArray& ir,
    std::shared_ptr<native::scene::SkiaResourceCache> resources = {},
    std::shared_ptr<native::scene::SkiaSceneState> state = {},
    const GrSurfaceCharacterization& target = {}, int timeMs = 0);
}
