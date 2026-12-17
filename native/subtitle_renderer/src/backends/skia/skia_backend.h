#pragma once
#include "../backend_selection.h"
#include "../render_backend.h"
#include "core/resolved_scene.h"
#include "core/prepared_scene.h"
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <vector>
namespace krok::subtitle::native {
// Device ownership/readback boundary. All subtitle paths and drawing live in the common core.
class SkiaBackend final : public RenderBackend {
public:
    explicit SkiaBackend(const SkiaOptions& options);
    ~SkiaBackend() override;
    BackendCaps capabilities() const override;
    BackendDiagnostics diagnostics() const override;
    ProbeResult renderProbe(const ProbeOptions&) override;
    void configure(const RenderScene&) override;
    void configureResolved(const ::subtitle::skia::ResolvedSubtitleInput&);
    // `input` lets export workers prepare their own scene copies; without it
    // every sequence renders on the owner thread.
    void configurePrepared(std::shared_ptr<const ::subtitle::skia::PreparedScene>,
                           std::shared_ptr<const ::subtitle::skia::ResolvedSubtitleInput> input = {},
                           ::subtitle::skia::ExportViewport viewport = {});
    const ::subtitle::skia::ExportViewport& exportViewport() const;
    const char* profile() const;
    ProbeResult renderFrame(int, bool = false) override;
    // One straight-RGBA export frame. `rgba` is valid only during the sink call.
    struct SequenceFrame {
        const std::uint8_t* rgba = nullptr;
        int width = 0, height = 0;
        std::size_t stride = 0;
        double renderMs = 0, readbackMs = 0;
        bool empty = false;
    };
    // `store` receives each rendered frame; `publish` then announces it. With
    // one worker both run on the owner thread, `publish(i)` right after
    // `store(i)`. With several, worker threads call `store` concurrently for
    // distinct indices and the owner calls `publish` in index order, each
    // after its `store` returned.
    struct SequenceSink {
        std::function<void(std::size_t, const SequenceFrame&)> store;
        std::function<void(std::size_t, int workers)> publish;
        bool memoryPressure = false;
    };
    // Renders `times` with up to `workers` threads, each owning a copy of the
    // scene, a surface and, on GPU, its own device on the selected adapter.
    // GPU recording of a frame overlaps the previous transfer; frames that draw
    // nothing skip the device. A worker that cannot be created or prepared is
    // dropped and the pool limit lowered. Worker allocation failures retry
    // unpublished frames on the owner. Other rendering errors propagate. Stops
    // before a frame once `cancelled` returns true. Returns the workers used.
    int renderSequence(const std::vector<int>& times, int workers, const std::function<bool()>& cancelled,
                       const SequenceSink& sink);
    NativePreviewResult presentFrame(int, const NativePreviewTarget&, int) override;
    NativeRenderOnlyResult renderFrameOnly(int, int) override;
    NativePreviewResult presentRendered(const NativePreviewTarget&, int, int) override;
    void closeNativePreview() override;
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
    void requireOwner() const;
    void resetSequenceTargets();
    [[noreturn]] void unavailable() const;
};
}
