#include "skia_backend.h"
#include "../backend_factory.h"
#include "raster/raster_surface.h"
#include "scene_input.h"
#include "include/core/SkColorSpace.h"
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <deque>
#include <exception>
#include <future>
#include <mutex>
#include "gpu/gpu_session.h"
#include <thread>

namespace krok::subtitle::native {
namespace {
using Clock = std::chrono::steady_clock;
using FrameStore = std::function<void(std::size_t, const SkiaBackend::SequenceFrame&)>;
constexpr int kMaxSequenceWorkers = 16;
// A throughput-only dip must outlast the tuner's six-range cooldown,
// its two-sample window and one already queued range. Pressure bypasses this.
constexpr int kIdleRangesBeforeRetirement = 10;

double msSince(Clock::time_point from) {
    return std::chrono::duration<double, std::milli>(Clock::now() - from).count();
}

// What one thread renders with. The owner and every export worker have their
// own; nothing here is shared between threads.
struct FrameTarget {
    const ::subtitle::skia::PreparedScene* prepared = nullptr;
    SkSurface* surface = nullptr;
    int cropTop = 0;
    std::vector<std::uint8_t>* zeros = nullptr;
    std::vector<std::uint8_t>* readback = nullptr;
#ifdef KROK_SKIA_GPU_ENABLED
    ::subtitle::skia::GpuSession* gpu = nullptr;
    std::array<sk_sp<SkSurface>, 2>* straight = nullptr;
    bool* asyncReadUnsupported = nullptr;
#endif
};

// Draws `tMs` and reads the surface back as straight RGBA into `bytes`.
void drawAndRead(const FrameTarget& target, int tMs, std::vector<std::uint8_t>& bytes,
                 double& renderMs, double& readbackMs) {
    const auto begin = Clock::now();
    target.prepared->draw(*target.surface->getCanvas(), tMs, target.cropTop);
    const auto rendered = Clock::now();
    const int width = target.surface->width(), height = target.surface->height();
    const std::size_t stride = std::size_t(width) * 4;
    bytes.resize(stride * std::size_t(height));
    auto info = SkImageInfo::Make(width, height, kRGBA_8888_SkColorType,
                                  kUnpremul_SkAlphaType, SkColorSpace::MakeSRGB());
    // Ganesh flushes and synchronizes the producing commands during this
    // read. Avoid a separate synchronous submission before the transfer.
    const bool read = target.surface->readPixels(info, bytes.data(), stride, 0, 0);
#ifdef KROK_SKIA_GPU_ENABLED
    if (target.gpu) {
        target.gpu->checkDevice();
        if (!read) throw ::subtitle::skia::GpuDeviceError("Skia GPU RGBA readback failed");
    }
#endif
    if (!read) throw BackendError("Skia RGBA readback failed");
    renderMs = std::chrono::duration<double, std::milli>(rendered - begin).count();
    readbackMs = msSince(rendered);
}

// Renders the frames `next` hands out, in the order it hands them out, and
// stores each one. GPU recording of a frame overlaps the previous transfer;
// frames that draw nothing skip the device.
void streamFrames(const FrameTarget& target, const std::vector<int>& times, const std::function<std::ptrdiff_t()>& next,
                  const std::function<bool()>& cancelled, const FrameStore& store) {
    const auto& prepared = *target.prepared;
    const int width = target.surface->width(), height = target.surface->height();
    const std::size_t stride = std::size_t(width) * 4;
    // A frame that only receives the transparent clear reads back as zeros.
    const auto emitEmpty = [&](std::size_t index) {
        auto& zeros = *target.zeros;
        if (zeros.size() != stride * std::size_t(height)) zeros.assign(stride * std::size_t(height), 0);
        store(index, {zeros.data(), width, height, stride, 0, 0, true});
    };
    const auto emitSynchronous = [&](std::size_t index, int tMs) {
        double renderMs = 0, readbackMs = 0;
        drawAndRead(target, tMs, *target.readback, renderMs, readbackMs);
        store(index, {target.readback->data(), width, height, stride, renderMs, readbackMs, false});
    };
#ifdef KROK_SKIA_GPU_ENABLED
    if (target.gpu && !*target.asyncReadUnsupported) {
        auto& gpu = *target.gpu;
        auto& straight = *target.straight;
        for (auto& surface : straight)
            if (!surface || surface->width() != width || surface->height() != height)
                surface = gpu.makeSurface(width, height);
        struct Pending {
            std::size_t index;
            int tMs;
            bool empty;
            int slot;
            double renderMs;
        };
        std::array<::subtitle::skia::AsyncStraightRead, 2> reads;
        // Outstanding callbacks reference `reads`; complete them on every exit.
        struct Drain {
            ::subtitle::skia::GpuSession& gpu;
            ~Drain() {
                try { gpu.drain(); } catch (...) {}
            }
        } drain{gpu};
        std::deque<Pending> pending;
        int nextSlot = 0;
        const auto deliver = [&](const Pending& frame) {
            if (frame.empty) return emitEmpty(frame.index);
            auto& read = reads[std::size_t(frame.slot)];
            const auto waiting = Clock::now();
            gpu.wait(read);
            const double waited = msSince(waiting);
            if (!read.result || read.result->count() != 1) {
                // Transfer buffers unavailable: keep the synchronous readback.
                read = {};
                *target.asyncReadUnsupported = true;
                return emitSynchronous(frame.index, frame.tMs);
            }
            store(frame.index, {static_cast<const std::uint8_t*>(read.result->data(0)), width, height,
                                read.result->rowBytes(0), frame.renderMs, waited, false});
            read = {};
        };
        for (;;) {
            if (cancelled()) return;
            const auto claimed = next();
            if (claimed < 0) break;
            const auto index = std::size_t(claimed);
            Pending frame{index, times[index], !prepared.hasContent(times[index]), -1, 0};
            if (!frame.empty) {
                const auto begin = Clock::now();
                prepared.draw(*target.surface->getCanvas(), frame.tMs, target.cropTop);
                frame.slot = nextSlot;
                nextSlot ^= 1;
                gpu.readStraightAsync(*target.surface, *straight[std::size_t(frame.slot)],
                                      reads[std::size_t(frame.slot)]);
                frame.renderMs = msSince(begin);
            }
            pending.push_back(frame);
            // Record this frame before waiting on the previous transfer.
            if (pending.size() > 1) {
                const auto oldest = pending.front();
                pending.pop_front();
                deliver(oldest);
            }
        }
        while (!pending.empty()) {
            const auto oldest = pending.front();
            pending.pop_front();
            deliver(oldest);
        }
        return;
    }
#endif
    for (;;) {
        if (cancelled()) return;
        const auto claimed = next();
        if (claimed < 0) break;
        const auto index = std::size_t(claimed);
        if (!prepared.hasContent(times[index])) emitEmpty(index);
        else emitSynchronous(index, times[index]);
    }
}

// One export worker thread. Everything it renders with is created, used and
// released on its own thread: Ganesh contexts are single-threaded, and the
// prepared scene keeps per-instance caches (glow passes, bitmap halos).
class SequenceWorker {
public:
    int idleRanges = 0;  // Only accessed by the backend owner between ranges.

    SequenceWorker() : thread_([this] { run(); }) {}
    ~SequenceWorker() {
        requestStop();
        thread_.join();
    }
    void requestStop() {
        {
            std::lock_guard lock(mutex_);
            stopping_ = true;
        }
        wake_.notify_all();
    }
    SequenceWorker(const SequenceWorker&) = delete;
    SequenceWorker& operator=(const SequenceWorker&) = delete;

    // Queues `job` for the worker thread. Jobs handle their own errors.
    void post(std::function<void(SequenceWorker&)> job) {
        {
            std::lock_guard lock(mutex_);
            jobs_.push_back(std::move(job));
        }
        wake_.notify_one();
    }

    // Builds this worker's copy of the scene and a surface of its size.
    void prepare(const std::shared_ptr<const ::subtitle::skia::ResolvedSubtitleInput>& input,
                 ::subtitle::skia::ExportViewport viewport = {}) {
        if (!prepared || preparedInput != input) {
            prepared.reset();
            preparedInput.reset();
            prepared = std::make_shared<const ::subtitle::skia::PreparedScene>(*input);
            preparedInput = input;
        }
        const int width = viewport.width > 0 ? viewport.width : prepared->width();
        const int height = viewport.height > 0 ? viewport.height : prepared->height();
        cropTop = viewport.top;
        if (surface && surface->width() == width && surface->height() == height) return;
#ifdef KROK_SKIA_GPU_ENABLED
        if (gpu) {
            straight = {};
            surface = gpu->makeSurface(width, height);
            return;
        }
#endif
        surface = ::subtitle::skia::makeRasterSurface(width, height);
    }

    FrameTarget target() {
        FrameTarget out;
        out.prepared = prepared.get();
        out.surface = surface.get();
        out.cropTop = cropTop;
        out.zeros = &zeros;
        out.readback = &readback;
#ifdef KROK_SKIA_GPU_ENABLED
        out.gpu = gpu.get();
        out.straight = &straight;
        out.asyncReadUnsupported = &asyncReadUnsupported;
#endif
        return out;
    }

#ifdef KROK_SKIA_GPU_ENABLED
    std::unique_ptr<::subtitle::skia::GpuSession> gpu;
#endif

private:
    void run() {
        for (;;) {
            std::function<void(SequenceWorker&)> job;
            {
                std::unique_lock lock(mutex_);
                wake_.wait(lock, [&] { return stopping_ || !jobs_.empty(); });
                if (jobs_.empty()) break;
                job = std::move(jobs_.front());
                jobs_.pop_front();
            }
            try { job(*this); } catch (...) {}
        }
        // Scene caches and surfaces hold device resources: release them
        // before the device, on the thread that used them.
        prepared.reset();
        preparedInput.reset();
#ifdef KROK_SKIA_GPU_ENABLED
        straight = {};
#endif
        surface.reset();
#ifdef KROK_SKIA_GPU_ENABLED
        gpu.reset();
#endif
    }

#ifdef KROK_SKIA_GPU_ENABLED
    std::array<sk_sp<SkSurface>, 2> straight;
    bool asyncReadUnsupported = false;
#endif
    sk_sp<SkSurface> surface;
    std::shared_ptr<const ::subtitle::skia::PreparedScene> prepared;
    int cropTop = 0;
    // Keeps the input alive so a new scene is never mistaken for the old one.
    std::shared_ptr<const ::subtitle::skia::ResolvedSubtitleInput> preparedInput;
    std::vector<std::uint8_t> zeros, readback;
    std::mutex mutex_;
    std::condition_variable wake_;
    std::deque<std::function<void(SequenceWorker&)>> jobs_;
    bool stopping_ = false;
    std::thread thread_;  // Last: starts after every member above exists.
};
}

struct SkiaBackend::Impl {
    std::thread::id owner = std::this_thread::get_id();
    BackendCaps caps;
    bool requireHardware = true;
#ifdef KROK_SKIA_GPU_ENABLED
    std::unique_ptr<::subtitle::skia::GpuSession> gpu;
    // Straight-RGBA conversion targets for the pipelined export readback.
    std::array<sk_sp<SkSurface>, 2> straight;
    bool asyncReadUnsupported = false;
#endif
    std::vector<std::uint8_t> zeros, readback;
    // Reverse destruction: prepared paths, surface, then the owning GPU session.
    sk_sp<SkSurface> surface;
    std::shared_ptr<const ::subtitle::skia::PreparedScene> prepared;
    // The source of `prepared`, from which export workers build their copies.
    std::shared_ptr<const ::subtitle::skia::ResolvedSubtitleInput> input;
    ::subtitle::skia::ExportViewport exportViewport;
    const char* profile = "p04_ascii_solid_wipe";
    // Lowered to the workers that exist when another cannot be created.
    int workerLimit = kMaxSequenceWorkers;
    // Last: workers stop and release their devices before the owner's.
    std::vector<std::unique_ptr<SequenceWorker>> workers;

    FrameTarget ownerTarget() {
        FrameTarget out;
        out.prepared = prepared.get();
        out.surface = surface.get();
        out.cropTop = exportViewport.top;
        out.zeros = &zeros;
        out.readback = &readback;
#ifdef KROK_SKIA_GPU_ENABLED
        out.gpu = gpu.get();
        out.straight = &straight;
        out.asyncReadUnsupported = &asyncReadUnsupported;
#endif
        return out;
    }

    void retireFrom(std::size_t keep) {
        // Let device teardown overlap, then join every retired thread before
        // the next frame can allocate its own buffers.
        for (auto i = keep; i < workers.size(); ++i) workers[i]->requestStop();
        workers.resize(keep);
    }

    std::future<void> initialize(SequenceWorker& worker) {
        const auto ready = std::make_shared<std::promise<void>>();
        auto initialized = ready->get_future();
#ifdef KROK_SKIA_GPU_ENABLED
        if (gpu) {
            worker.post([ready, adapter = gpu->info().device, hardware = requireHardware](SequenceWorker& self) {
                try {
                    self.gpu = ::subtitle::skia::makeGpuSession(hardware);
                    if (self.gpu->info().device != adapter)
                        throw BackendError("Skia export worker selected a different GPU adapter");
                    ready->set_value();
                } catch (...) { ready->set_exception(std::current_exception()); }
            });
            return initialized;
        }
#endif
        ready->set_value();
        return initialized;
    }

    // Return only the active prefix. Keep spare devices through brief tuner
    // reversals, then join idle workers here, after the previous range drained.
    int selectWorkers(int wanted, bool memoryPressure) {
        // Only the next range can already be queued with the old count.
        // Python owns the recovery budget and decides when to request more.
        wanted = std::min(wanted, workerLimit);
        workerLimit = kMaxSequenceWorkers;
        if (wanted < 2) wanted = 0;  // Single-threaded ranges run on the owner.
        for (int i = 0; i < int(workers.size()); ++i) {
            auto& idle = workers[std::size_t(i)]->idleRanges;
            if (i < wanted) idle = 0;
            else ++idle;
        }
        // Higher indices have been idle at least as long as lower ones.
        auto keep = workers.size();
        while (int(keep) > wanted &&
               (memoryPressure || workers[keep - 1]->idleRanges >= kIdleRangesBeforeRetirement))
            --keep;
        retireFrom(keep);

        // Starting two sessions is the costliest transition (owner to pool).
        // Bound concurrent driver initialization even for a 16-worker trial.
        while (int(workers.size()) < wanted) {
            const int batch = std::min(wanted - int(workers.size()), memoryPressure ? 1 : 2);
            std::array<std::unique_ptr<SequenceWorker>, 2> pending;
            std::array<std::future<void>, 2> ready;
            try {
                for (int i = 0; i < batch; ++i) {
                    pending[i] = std::make_unique<SequenceWorker>();
                    ready[i] = initialize(*pending[i]);
                }
                for (int i = 0; i < batch; ++i) {
                    ready[i].get();
                    workers.push_back(std::move(pending[i]));
                }
            } catch (const std::exception& error) {
                std::fprintf(stderr, "Skia export worker %d unavailable: %s\n", int(workers.size()) + 1, error.what());
                workerLimit = int(workers.size());
                if (workerLimit < 2) retireFrom(0);
                break;
            }
        }
        return std::min(wanted, int(workers.size()));
    }
};
SkiaBackend::SkiaBackend(const SkiaOptions& options) : impl_(std::make_unique<Impl>()) {
    auto& caps = impl_->caps;
    caps.backend = "skia";
    caps.supportsGlyphs = true;  // Limited by the explicit P04 input validator.
    caps.supportsTransparentSurface = true;
    caps.supportsStagingReadback = true;
    impl_->requireHardware = options.requireHardware;
    if (options.target == SkiaTarget::Raster) {
        impl_->surface = ::subtitle::skia::makeRasterSurface(1, 1);
        caps.adapterName = "Skia Raster CPU";
        caps.api = "raster";
        caps.executionTarget = "raster";
    } else if (options.target == SkiaTarget::Gpu) {
#ifdef KROK_SKIA_GPU_ENABLED
        impl_->gpu = ::subtitle::skia::makeGpuSession(options.requireHardware);
        const auto& device = impl_->gpu->info();
        caps.adapterName = device.device;
        caps.driver = device.driver;
        caps.hardware = device.hardware;
        caps.api = device.api;
        caps.executionTarget = "gpu";
#else
        throw BackendError("此构建未启用 Skia GPU，不能隐式改用 CPU");
#endif
    } else throw BackendError("无效的 Skia 执行目标");
}
SkiaBackend::~SkiaBackend() = default;
void SkiaBackend::requireOwner() const {
    if (impl_->owner != std::this_thread::get_id()) throw BackendError("Skia 后端必须在所属线程调用");
}
[[noreturn]] void SkiaBackend::unavailable() const {
    requireOwner();
    throw BackendError("Skia P04 尚不支持此直画/探针操作");
}
BackendCaps SkiaBackend::capabilities() const { requireOwner(); return impl_->caps; }
BackendDiagnostics SkiaBackend::diagnostics() const {
    requireOwner();
    BackendDiagnostics out;
    out.realizationEnabled = false;
    out.resourceCacheEnabled = false;
    out.glowDirtyRectEnabled = false;
    return out;
}
ProbeResult SkiaBackend::renderProbe(const ProbeOptions&) { unavailable(); }
void SkiaBackend::configure(const RenderScene& scene) {
    requireOwner();
    // Transactional prepare: a rejected configure preserves the previous scene.
    auto prepared = std::make_unique<::subtitle::skia::PreparedScene>(skiaSceneInput(scene));
    sk_sp<SkSurface> surface;
#ifdef KROK_SKIA_GPU_ENABLED
    if (impl_->gpu) surface = impl_->gpu->makeSurface(scene.width, scene.height);
    else
#endif
        surface = ::subtitle::skia::makeRasterSurface(scene.width, scene.height);
    impl_->surface = std::move(surface);
    impl_->prepared = std::move(prepared);
    impl_->input.reset();
    impl_->exportViewport = {0, scene.width, scene.height};
    impl_->profile = "p04_ascii_solid_wipe";
    resetSequenceTargets();
}
const char* SkiaBackend::profile() const { requireOwner(); return impl_->profile; }
const ::subtitle::skia::ExportViewport& SkiaBackend::exportViewport() const {
    requireOwner();
    return impl_->exportViewport;
}
void SkiaBackend::configureResolved(const ::subtitle::skia::ResolvedSubtitleInput& input) {
    requireOwner();
    configurePrepared(std::make_shared<const ::subtitle::skia::PreparedScene>(input));
}
void SkiaBackend::configurePrepared(std::shared_ptr<const ::subtitle::skia::PreparedScene> prepared,
                                    std::shared_ptr<const ::subtitle::skia::ResolvedSubtitleInput> input,
                                    ::subtitle::skia::ExportViewport viewport) {
    requireOwner();
    if (!prepared) throw BackendError("Skia prepared scene is missing");
    const auto effectiveViewport = viewport.width > 0 && viewport.height > 0
        ? viewport
        : ::subtitle::skia::ExportViewport{0, prepared->width(), prepared->height()};
    auto surface = impl_->surface;
    const int targetWidth = effectiveViewport.width;
    const int targetHeight = effectiveViewport.height;
    if (!surface || surface->width() != targetWidth || surface->height() != targetHeight) {
#ifdef KROK_SKIA_GPU_ENABLED
        if (impl_->gpu) surface = impl_->gpu->makeSurface(targetWidth, targetHeight);
        else
#endif
            surface = ::subtitle::skia::makeRasterSurface(targetWidth, targetHeight);
    }
    impl_->surface = std::move(surface);
    impl_->prepared = std::move(prepared);
    impl_->input = std::move(input);
    impl_->exportViewport = effectiveViewport;
    impl_->profile = "p05_resolved_horizontal";
    resetSequenceTargets();
}
ProbeResult SkiaBackend::renderFrame(int tMs, bool compactBands) {
    requireOwner();
    if (!impl_->prepared) throw BackendError("Skia scene is not configured");
    if (compactBands) throw BackendError("Skia P04 does not support compact bands");
    ProbeResult result;
    auto& out = result.surface;
    drawAndRead(impl_->ownerTarget(), tMs, out.bytes, result.renderMs, result.readbackMs);
    out.width = impl_->surface->width();
    out.height = impl_->surface->height();
    out.stride = out.width * 4;
    return result;
}
void SkiaBackend::resetSequenceTargets() {
#ifdef KROK_SKIA_GPU_ENABLED
    // Pending reads never outlive renderSequence(), so the targets are idle here.
    impl_->straight = {};
#endif
    impl_->zeros.clear();
}

int SkiaBackend::renderSequence(const std::vector<int>& times, int workers, const std::function<bool()>& cancelled,
                                const SequenceSink& sink) {
    requireOwner();
    if (!impl_->prepared) throw BackendError("Skia scene is not configured");
    const std::size_t count = times.size();
    std::atomic<std::ptrdiff_t> claim{0};
    const std::function<std::ptrdiff_t()> next = [&]() -> std::ptrdiff_t {
        const auto index = claim.fetch_add(1);
        return index < std::ptrdiff_t(count) ? index : -1;
    };
    const bool recovering = impl_->workerLimit < 2;
    const auto renderOnOwner = [&] {
        auto target = impl_->ownerTarget();
#ifdef KROK_SKIA_GPU_ENABLED
        // Avoid allocating two extra full-size textures on the owner during
        // a brief dip or while recovering from a worker allocation failure.
        bool synchronous = true;
        if (sink.memoryPressure || recovering || impl_->workerLimit < 2 || !impl_->workers.empty()) {
            impl_->straight = {};
            target.asyncReadUnsupported = &synchronous;
        }
#endif
        streamFrames(target, times, next, cancelled, [&](std::size_t index, const SequenceFrame& frame) {
            sink.store(index, frame);
            sink.publish(index, 1);
        });
        return 1;
    };
    int wanted = std::clamp(workers, 1, kMaxSequenceWorkers);
    // Workers prepare their own scene copies from the resolved input.
    if (!impl_->input) wanted = 1;
    wanted = int(std::min<std::size_t>(std::size_t(wanted), count));
    const int pool = impl_->selectWorkers(wanted, sink.memoryPressure);
    if (pool < 2) return renderOnOwner();

    // Shared with the jobs, which may still be releasing the lock when the
    // owner sees the last of them finish.
    struct State {
        std::mutex mutex;
        std::condition_variable changed;
        std::vector<char> stored, dropped;
        std::exception_ptr failure;
        std::atomic<bool> stop{false};
        int running = 0;
    };
    const auto state = std::make_shared<State>();
    state->stored.assign(count, 0);
    state->dropped.assign(std::size_t(pool), 0);
    const std::function<bool()> stopped = [&] { return state->stop.load() || cancelled(); };
    const auto input = impl_->input;
    const auto exportViewport = impl_->exportViewport;
    // Jobs reference the locals above: never leave before every job finished.
    struct Join {
        State& state;
        ~Join() {
            state.stop = true;
            std::unique_lock lock(state.mutex);
            state.changed.wait(lock, [&] { return state.running == 0; });
        }
    } join{*state};
    for (int k = 0; k < pool; ++k) {
        // post() can throw on allocation. Count only queued jobs, otherwise
        // Join would wait forever for a worker that never received its job.
        std::lock_guard posting(state->mutex);
        impl_->workers[std::size_t(k)]->post([&, k, input, state](SequenceWorker& worker) {
            bool ready = false;
            try {
                worker.prepare(input, exportViewport);
                ready = true;
            } catch (const std::exception& error) {
                // Allocation trouble on one worker: the others claim its frames.
                std::fprintf(stderr, "Skia export worker %d dropped: %s\n", k + 1, error.what());
            } catch (...) {
            }
            if (!ready) {
                std::lock_guard lock(state->mutex);
                state->dropped[std::size_t(k)] = 1;
            } else {
                try {
                    streamFrames(worker.target(), times, next, stopped,
                                 [&](std::size_t index, const SequenceFrame& frame) {
                                     sink.store(index, frame);
                                     {
                                         std::lock_guard lock(state->mutex);
                                         state->stored[index] = 1;
                                     }
                                     state->changed.notify_all();
                                 });
                } catch (...) {
                    std::lock_guard lock(state->mutex);
                    if (!state->failure) state->failure = std::current_exception();
                    state->stop = true;
                }
            }
            std::lock_guard lock(state->mutex);
            --state->running;
            state->changed.notify_all();
        });
        ++state->running;
    }

    std::size_t published = 0;
    std::exception_ptr publishFailure;
    {
        std::unique_lock lock(state->mutex);
        while (published < count) {
            state->changed.wait(lock, [&] {
                return state->stored[published] || state->failure || state->running == 0;
            });
            if (!state->stored[published]) break;  // A failure, cancellation, or no worker could prepare.
            const int active = pool - int(std::count(state->dropped.begin(), state->dropped.end(), 1));
            lock.unlock();
            try {
                sink.publish(published, active);
            } catch (...) {
                publishFailure = std::current_exception();
                lock.lock();
                break;
            }
            lock.lock();
            ++published;
        }
        state->stop = true;
        state->changed.wait(lock, [&] { return state->running == 0; });
    }
    // Retire the workers that could not prepare; they would fail again.
    if (std::count(state->dropped.begin(), state->dropped.end(), 1) > 0) {
        std::vector<std::unique_ptr<SequenceWorker>> kept;
        for (int k = 0; k < int(impl_->workers.size()); ++k)
            if (k >= pool || !state->dropped[std::size_t(k)]) kept.push_back(std::move(impl_->workers[std::size_t(k)]));
        impl_->workers = std::move(kept);
        impl_->workerLimit = std::min(impl_->workerLimit, int(impl_->workers.size()));
        if (impl_->workerLimit < 2) impl_->retireFrom(0);
    }
    if (publishFailure) std::rethrow_exception(publishFailure);
    if (state->failure) {
        try {
            std::rethrow_exception(state->failure);
        } catch (const ::subtitle::skia::GpuAllocationError&) {
            // The owner has a separate device context. Device loss and
            // other errors must still propagate to the export retry policy.
        } catch (const std::bad_alloc&) {
            // Release worker copies before retrying a host allocation too.
        }
        // All jobs have drained. Never touch a slot already sent to FFmpeg.
        impl_->retireFrom(0);
        impl_->workerLimit = 1;
        claim.store(std::ptrdiff_t(published));
        return renderOnOwner();
    }
    if (published == count || cancelled()) return pool;
    // Only reachable when no worker could prepare, so no frame was claimed.
    if (claim.load() != 0) throw BackendError("Skia export workers stopped before every frame was rendered");
    return renderOnOwner();
}

NativePreviewResult SkiaBackend::presentFrame(int, const NativePreviewTarget&, int) { unavailable(); }
NativeRenderOnlyResult SkiaBackend::renderFrameOnly(int, int) { unavailable(); }
NativePreviewResult SkiaBackend::presentRendered(const NativePreviewTarget&, int, int) { unavailable(); }
void SkiaBackend::closeNativePreview() { requireOwner(); }
std::unique_ptr<RenderBackend> makeBackend(const SkiaOptions& options) {
    return std::make_unique<SkiaBackend>(options);
}
}
