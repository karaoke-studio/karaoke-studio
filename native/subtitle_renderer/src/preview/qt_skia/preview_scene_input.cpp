#include "preview_scene_input.h"
#include "backends/skia/resolved_input.h"
#include "core/prepared_scene.h"
#include "backends/skia/skia_scene_state.h"
#include "include/core/SkCanvas.h"
#include "include/private/chromium/GrDeferredDisplayListRecorder.h"
#include <QtCore/QJsonDocument>
#include <exception>
#include <algorithm>

namespace krok::subtitle::preview {
PreviewSceneResult preparePreviewScene(const QByteArray& ir, std::shared_ptr<native::scene::SkiaResourceCache> resources,
    std::shared_ptr<native::scene::SkiaSceneState> state,
    const GrSurfaceCharacterization& target, int timeMs) {
    const auto document = QJsonDocument::fromJson(ir);
    if (!document.isObject()) return {nullptr, QStringLiteral("Skia 预览场景必须为 JSON 对象")};
    try {
        if (!state) state = std::make_shared<native::scene::SkiaSceneState>();
        auto candidate = state->prepare(document.object(), resources.get());
        state->accept(candidate);
        auto recording = target.isValid() ? recordPreviewFrame(candidate.input, target, timeMs) : nullptr;
        return {std::move(candidate.prepared), {}, std::move(recording), timeMs};
    } catch (const std::exception& error) {
        return {nullptr, QString::fromUtf8(error.what())};
    }
}

std::shared_ptr<PreviewRecordedFrame> recordPreviewFrame(
    std::shared_ptr<const ::subtitle::skia::ResolvedSubtitleInput> input,
    const GrSurfaceCharacterization& target, int timeMs) {
    try {
        GrDeferredDisplayListRecorder recorder(target);
        auto* canvas = recorder.getCanvas();
        if (!input || !canvas) return {};
        // Keep all mutable glow/bitmap caches private to this CPU recording;
        // the live scene's caches remain confined to the render owner.
        // Prepare private caches only for lines this frame can draw. Use the
        // core's particle visibility rule, preserving out-of-window trails.
        auto visible = *input;
        std::erase_if(visible.lines, [timeMs](const auto& line) {
            if (!line.titleWindows.empty())
                return std::ranges::none_of(line.titleWindows, [timeMs](const auto& window) {
                    return window.startMs <= timeMs && timeMs <= window.endMs;
                });
            return (timeMs < line.startMs || timeMs >= line.endMs)
                && !line.particleVisibility.outside(line.particles, timeMs, line.startMs);
        });
        ::subtitle::skia::PreparedScene scene(visible);
        canvas->scale(float(target.width()) / scene.width(), float(target.height()) / scene.height());
        scene.draw(*canvas, timeMs);
        auto commands = recorder.detach();
        if (!commands) return {};
        return std::make_shared<PreviewRecordedFrame>(PreviewRecordedFrame{std::move(commands)});
    } catch (const std::exception&) {
        // Recording is an optimization. Unsupported recording targets retain
        // the existing owner-thread draw, including its original error path.
        return {};
    }
}
}
