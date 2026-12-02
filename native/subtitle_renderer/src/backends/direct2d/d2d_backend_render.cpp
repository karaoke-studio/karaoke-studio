#include "d2d_backend.h"

#include <cstdio>
#include <cstdlib>
#include "../../diagnostics/native_trace.h"
#include "../../effects/wipe_clock.h"
#include "d2d_backend_internal.h"
#include "d2d_fx.h"
#include "d2d_geometry_resources.h"
#include "d2d_opacity_layer.h"
#include "d2d_paint_resources.h"
#include "d2d_runtime_support.h"
#include "../signal_state.h"

#include <d2d1_2.h>
#include <d2d1effects.h>
#include <d2d1helper.h>

#include <algorithm>
#include <chrono>
#include <stdexcept>
#include <cmath>
#include <cstring>
#include <limits>
#include <mutex>
#include <tuple>

namespace krok::subtitle::native {

using diagnostics::nativeTrace;

using Clock = direct2d::RuntimeClock;
using effects::burstParticlesAt;
using direct2d::checkHr;
using direct2d::createPaintBrush;
using direct2d::createNoiseMaskBrush;
using direct2d::createScanlineColumnBitmap;
using direct2d::createScanlineMaskBrush;
using direct2d::createScanlinePillarBrush;
using direct2d::elapsedMs;
using effects::fallEntryLeadMs;
using effects::fxSpriteForKind;
using effects::fxUnitHash;
using effects::FxParticle;
using effects::GlowHaloStroke;
using effects::kGlowEchoCopies;
using effects::kGlowEchoDecay;
using effects::kGlowEchoPitchEm;
using effects::kGlowHaloStrokes;
using effects::GeoCharState;
using direct2d::geoCharMatrix;
using effects::geoCharState;
using effects::kStrokeFlashAlpha;
using effects::scanlineColumnPixels;
using effects::kStrokeFlashMinWidthEm;
using effects::kStrokeFlashMs;
using effects::kStrokeFlashWidthBoost;
using direct2d::OpacityLayerScope;
using direct2d::rectAreaPx;
using direct2d::rubyPaintBounds;
using direct2d::steadyNowMs;
using direct2d::updatePaintBrush;

namespace {

RgbaColor brightenHsvValue(const RgbaColor &source, float amount) {
    amount = std::clamp(amount, 0.0f, 1.0f);
    const float maximum = static_cast<float>(std::max({
        source.red, source.green, source.blue
    }));
    const float raised = maximum + (255.0f - maximum) * amount;
    if (maximum <= 0.0f) {
        const auto value = static_cast<std::uint8_t>(std::lround(raised));
        return RgbaColor{value, value, value, source.alpha};
    }
    const float scale = raised / maximum;
    const auto channel = [&](std::uint8_t value) {
        return static_cast<std::uint8_t>(std::lround(std::min(
            static_cast<float>(value) * scale, 255.0f
        )));
    };
    return RgbaColor{
        channel(source.red), channel(source.green), channel(source.blue), source.alpha
    };
}

PaintStyle brightenPaintHsvValue(const PaintStyle &source, float amount) {
    PaintStyle result = source;
    result.color = brightenHsvValue(result.color, amount);
    for (PaintStop &stop : result.stops) {
        stop.color = brightenHsvValue(stop.color, amount);
    }
    return result;
}

PaintStyle solidPaint(const RgbaColor &color) {
    PaintStyle result;
    result.mode = "solid";
    result.color = color;
    return result;
}

// 2026-10 粒子装饰规格：按位置采样一份 PaintStyle（0..1）——渐变按 8bit
// 通道线性插值、拼色分段常数。与 painter._fx_fill_color_at 镜像。
RgbaColor paintColorAt(const PaintStyle &paint, float position) {
    const auto &stops = paint.stops;
    if (stops.empty()) {
        return paint.color;
    }
    position = std::clamp(position, 0.0f, 1.0f);
    const bool split = paint.mode == "split_vertical";
    if (split) {
        // 拼色带语义（与 createPaintBrush 的重复停止点硬边一致）：每个
        // 停止点标记该色起点，取最后一个起点 <= position 的颜色。
        RgbaColor active = stops.front().color;
        for (const PaintStop &stop : stops) {
            if (position >= stop.position) {
                active = stop.color;
            } else {
                break;
            }
        }
        return active;
    }
    if (position <= stops.front().position) {
        return stops.front().color;
    }
    for (std::size_t index = 0; index + 1 < stops.size(); ++index) {
        const PaintStop &s0 = stops[index];
        const PaintStop &s1 = stops[index + 1];
        if (position <= s1.position) {
            const float span = s1.position - s0.position;
            const float t = span > 0.0f ? (position - s0.position) / span : 0.0f;
            const auto channel = [&](std::uint8_t a, std::uint8_t b) {
                return static_cast<std::uint8_t>(
                    std::lround(a + (static_cast<float>(b) - a) * t)
                );
            };
            return RgbaColor{
                channel(s0.color.red, s1.color.red),
                channel(s0.color.green, s1.color.green),
                channel(s0.color.blue, s1.color.blue),
                channel(s0.color.alpha, s1.color.alpha),
            };
        }
    }
    return stops.back().color;
}

}  // namespace

ProbeResult Direct2DGpuBackend::renderFrame(int tMs, bool compactBands) {
    return renderFrameInternal(tMs, compactBands, true);
}

ProbeResult Direct2DGpuBackend::renderFrameInternal(
    int tMs,
    bool compactBands,
    bool readback,
    int frameStoreIndex
) {
    if (!impl_->configured) {
        throw BackendError("GPU backend is not configured");
    }
    impl_->renderActive.store(true, std::memory_order_release);
    struct RenderActivityGuard {
        Impl *impl = nullptr;
        ~RenderActivityGuard() {
            impl->lastRenderCompletedMs.store(
                steadyNowMs(), std::memory_order_release
            );
            impl->firstFrameCompleted.store(true, std::memory_order_release);
            impl->renderActive.store(false, std::memory_order_release);
        }
    } renderActivityGuard{impl_.get()};
    // The prewarmer builds realizations on a second DeviceContext and only
    // publishes completed COM resources between frames. Holding this lock for
    // the frame keeps CachedChar realization slots race-free without blocking
    // the expensive creation work itself.
    std::lock_guard<std::mutex> realizationLock(impl_->realizationMutex);
    const RenderScene &scene = impl_->scene;
    const TextStyle &baseStyle = scene.style;
    ProbeResult::FrameDiagnostics frameDiagnostics;
    frameDiagnostics.countersEnabled = impl_->countersEnabled;
    const auto count = [&](std::uint64_t &counter, std::uint64_t amount = 1) {
        if (impl_->countersEnabled) {
            counter += amount;
        }
    };
    const auto finalizeDiagnostics = [&](ProbeResult &result) {
        result.frameDiagnostics = frameDiagnostics;
        if (!impl_->countersEnabled) {
            return;
        }
        BackendDiagnostics &total = impl_->diagnostics;
        ++total.framesRendered;
        total.brushCreated += frameDiagnostics.brushCreated;
        total.geometryCreatedStable += frameDiagnostics.geometryCreatedStable;
        total.geometryCreatedDynamic += frameDiagnostics.geometryCreatedDynamic;
        total.realizationHit += frameDiagnostics.realizationHit;
        total.realizationMiss += frameDiagnostics.realizationMiss;
        total.strokeDraw += frameDiagnostics.strokeDraw;
        total.stroke2Draw += frameDiagnostics.stroke2Draw;
        total.glowSourceAreaPx += frameDiagnostics.glowSourceAreaPx;
        total.layerPush += frameDiagnostics.layerPush;
        total.animationLayoutMs += frameDiagnostics.animationLayoutMs;
        total.geometryMs += frameDiagnostics.geometryMs;
        total.strokeMs += frameDiagnostics.strokeMs;
        total.glowMs += frameDiagnostics.glowMs;
        total.gpuWaitMs += frameDiagnostics.gpuWaitMs;
        total.readbackCopyMs += frameDiagnostics.readbackCopyMs;
    };

    D3D11_TEXTURE2D_DESC targetDesc{};
    targetDesc.Width = static_cast<UINT>(scene.width);
    targetDesc.Height = static_cast<UINT>(scene.height);
    targetDesc.MipLevels = 1;
    targetDesc.ArraySize = 1;
    targetDesc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    targetDesc.SampleDesc.Count = 1;
    targetDesc.Usage = D3D11_USAGE_DEFAULT;
    targetDesc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;

    const D2D1_BITMAP_PROPERTIES1 bitmapProperties = D2D1::BitmapProperties1(
        D2D1_BITMAP_OPTIONS_TARGET,
        D2D1::PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED),
        96.0f,
        96.0f
    );
    const auto createTargetPair = [&](
        Microsoft::WRL::ComPtr<ID3D11Texture2D> &texture,
        Microsoft::WRL::ComPtr<ID2D1Bitmap1> &bitmap,
        const char *operation
    ) {
        checkHr(
            device_.d3dDevice()->CreateTexture2D(
                &targetDesc,
                nullptr,
                texture.ReleaseAndGetAddressOf()
            ),
            operation,
            device_
        );
        Microsoft::WRL::ComPtr<IDXGISurface> targetSurface;
        checkHr(texture.As(&targetSurface), operation, device_);
        checkHr(
            device_.d2dContext()->CreateBitmapFromDxgiSurface(
                targetSurface.Get(),
                &bitmapProperties,
                bitmap.ReleaseAndGetAddressOf()
            ),
            operation,
            device_
        );
    };
    ID3D11Texture2D *targetTexture = nullptr;
    ID2D1Bitmap1 *targetBitmap = nullptr;
    if (frameStoreIndex >= 0) {
        Impl::FrameStoreSlot &slot = impl_->frameStore[
            static_cast<std::size_t>(frameStoreIndex)
        ];
        if (!slot.texture || !slot.bitmap) {
            createTargetPair(
                slot.texture,
                slot.bitmap,
                "frame store slot target"
            );
        }
        targetTexture = slot.texture.Get();
        targetBitmap = slot.bitmap.Get();
    } else {
        if (!impl_->frameTargetTexture || !impl_->frameTargetBitmap) {
            createTargetPair(
                impl_->frameTargetTexture,
                impl_->frameTargetBitmap,
                "frame target"
            );
        }
        targetTexture = impl_->frameTargetTexture.Get();
        targetBitmap = impl_->frameTargetBitmap.Get();
    }
    if (readback && !impl_->frameStagingTexture) {
        D3D11_TEXTURE2D_DESC stagingDesc = targetDesc;
        stagingDesc.Usage = D3D11_USAGE_STAGING;
        stagingDesc.BindFlags = 0;
        stagingDesc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        checkHr(
            device_.d3dDevice()->CreateTexture2D(
                &stagingDesc,
                nullptr,
                impl_->frameStagingTexture.ReleaseAndGetAddressOf()
            ),
            "ID3D11Device::CreateTexture2D(frame staging)",
            device_
        );
    }

    const auto renderStart = Clock::now();
    ID2D1DeviceContext *context = device_.d2dContext();
    auto endDrawMeasured = [&](
        const char *operation,
        double &phaseMs,
        std::uint64_t &phaseCount
    ) {
        const auto started = Clock::now();
        const HRESULT result = context->EndDraw();
        const double durationMs = elapsedMs(started);
        frameDiagnostics.endDrawWaitMs += durationMs;
        phaseMs += durationMs;
        ++frameDiagnostics.endDrawCount;
        ++phaseCount;
        checkHr(result, operation, device_);
    };
    context->SetTransform(D2D1::Matrix3x2F::Identity());
    context->SetTarget(nullptr);

    // Glow scratch bitmaps and GaussianBlur effects live on impl_ so steady
    // state playback allocates nothing; entries rewind per line once the
    // line's composite has been flushed to the frame target.
    impl_->glowScratchInUse = 0;
    impl_->glowEffectInUse = 0;
    impl_->decorTintEffectInUse = 0;
    impl_->decorBlurEffectInUse = 0;
    impl_->decorCompositeEffectInUse = 0;
    auto acquireGlowScratch = [&](float requestedWidth,
                                  float requestedHeight) -> ID2D1Bitmap1 * {
        const UINT32 width = impl_->glowDirtyRectEnabled
            ? static_cast<UINT32>(std::max(
                std::ceil(static_cast<double>(requestedWidth)), 1.0
            ))
            : static_cast<UINT32>(scene.width);
        const UINT32 height = impl_->glowDirtyRectEnabled
            ? static_cast<UINT32>(std::max(
                std::ceil(static_cast<double>(requestedHeight)), 1.0
            ))
            : static_cast<UINT32>(scene.height);
        const std::size_t index = impl_->glowScratchInUse++;
        if (index >= impl_->glowScratchPool.size()) {
            impl_->glowScratchPool.emplace_back();
        }
        Impl::GlowScratch &scratch = impl_->glowScratchPool[index];
        if (scratch.bitmap
            && scratch.width >= width
            && scratch.height >= height) {
            return scratch.bitmap.Get();
        }
        scratch.width = std::max(scratch.width, width);
        scratch.height = std::max(scratch.height, height);
        scratch.bitmap.Reset();
        checkHr(
            context->CreateBitmap(
                D2D1::SizeU(
                    scratch.width,
                    scratch.height
                ),
                nullptr,
                0,
                &bitmapProperties,
                scratch.bitmap.ReleaseAndGetAddressOf()
            ),
            "ID2D1DeviceContext::CreateBitmap(glow scratch)",
            device_
        );
        return scratch.bitmap.Get();
    };
    auto acquireGlowEffect = [&]() -> ID2D1Effect * {
        if (impl_->glowEffectInUse < impl_->glowEffectPool.size()) {
            return impl_->glowEffectPool[impl_->glowEffectInUse++].Get();
        }
        Microsoft::WRL::ComPtr<ID2D1Effect> effect;
        checkHr(
            context->CreateEffect(
                CLSID_D2D1GaussianBlur, effect.ReleaseAndGetAddressOf()
            ),
            "ID2D1DeviceContext::CreateEffect(GaussianBlur)",
            device_
        );
        impl_->glowEffectPool.push_back(effect);
        ++impl_->glowEffectInUse;
        return impl_->glowEffectPool.back().Get();
    };

    auto noiseMask = [&](int level, bool streaks) -> ID2D1Bitmap1 * {
        auto &bitmap = impl_->noiseMasks[streaks ? 65 : level];
        if (!bitmap) {
            const auto pixels = effects::noiseMaskPixels(level, streaks);
            const auto properties = D2D1::BitmapProperties1(
                D2D1_BITMAP_OPTIONS_NONE,
                D2D1::PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED)
            );
            checkHr(context->CreateBitmap(D2D1::SizeU(128, 128), pixels.data(),
                128 * 4, properties, bitmap.ReleaseAndGetAddressOf()),
                "CreateBitmap(noise tile)", device_);
        }
        return bitmap.Get();
    };

    const bool hasViewportTransform = scene.viewportScale != 1.0f
        || scene.viewportRotation != 0.0f
        || scene.viewportOffsetX != 0.0f
        || scene.viewportOffsetY != 0.0f;
    float viewportFractionX = 0.5f;
    float viewportFractionY = 0.5f;
    if (scene.viewportAlign.find("left") != std::string::npos) {
        viewportFractionX = 0.0f;
    } else if (scene.viewportAlign.find("right") != std::string::npos) {
        viewportFractionX = 1.0f;
    }
    if (scene.viewportAlign.find("top") != std::string::npos) {
        viewportFractionY = 0.0f;
    } else if (scene.viewportAlign.find("bottom") != std::string::npos) {
        viewportFractionY = 1.0f;
    }
    const D2D1_POINT_2F viewportPivot = D2D1::Point2F(
        static_cast<float>(scene.width) * viewportFractionX,
        static_cast<float>(scene.height) * viewportFractionY
    );
    const D2D1_MATRIX_3X2_F viewportTransform = hasViewportTransform
        ? D2D1::Matrix3x2F::Translation(-viewportPivot.x, -viewportPivot.y)
            * D2D1::Matrix3x2F::Scale(scene.viewportScale, scene.viewportScale)
            * D2D1::Matrix3x2F::Rotation(scene.viewportRotation)
            * D2D1::Matrix3x2F::Translation(
                viewportPivot.x + scene.viewportOffsetX,
                viewportPivot.y + scene.viewportOffsetY
            )
        : D2D1::Matrix3x2F::Identity();
    auto overlayOpacityAt = [&](const Impl::CachedLine &line) {
        if (!line.staticOverlay) {
            return 1.0f;
        }
        float best = 0.0f;
        for (const DisplayWindow &window : line.displayWindows) {
            if (window.endMs <= window.startMs
                || tMs < window.startMs
                || tMs > window.endMs) {
                continue;
            }
            float opacity = 1.0f;
            const int fadeInMs = window.fadeInMs >= 0
                ? window.fadeInMs
                : line.fadeInMs;
            const int fadeOutMs = window.fadeOutMs >= 0
                ? window.fadeOutMs
                : line.fadeOutMs;
            if (fadeInMs > 0 && tMs < window.startMs + fadeInMs) {
                opacity = std::min(
                    opacity,
                    static_cast<float>(tMs - window.startMs)
                        / static_cast<float>(fadeInMs)
                );
            }
            if (fadeOutMs > 0 && tMs > window.endMs - fadeOutMs) {
                opacity = std::min(
                    opacity,
                    static_cast<float>(window.endMs - tMs)
                        / static_cast<float>(fadeOutMs)
                );
            }
            best = std::max(best, std::clamp(opacity, 0.0f, 1.0f));
        }
        return best;
    };
    struct LineAnimationState {
        float opacity = 1.0f;
        float dx = 0.0f;
        float dy = 0.0f;
    };
    auto lineEntryAnimationAt = [&](const Impl::CachedLine &line) {
        // 入场分量（镜像 Painter 的 line_animation_state(entry_only=True)）：
        // auto 档指示灯入场与正文同步、退场不跟随（独立悬浮模块靠自身
        // 倒计时转场淡出）。
        LineAnimationState state;
        if (line.staticOverlay || line.displayWindows.empty()) {
            return state;
        }
        const DisplayWindow &window = line.displayWindows.front();
        const auto progress = [](int elapsedMs, int durationMs) {
            if (durationMs <= 0) {
                return 1.0f;
            }
            return std::clamp(
                static_cast<float>(elapsedMs) / static_cast<float>(durationMs),
                0.0f,
                1.0f
            );
        };
        if (line.entryAnimation != "none" && line.entryDurationMs > 0) {
            const float linear = progress(tMs - window.startMs, line.entryDurationMs);
            const float eased = 1.0f - (1.0f - linear) * (1.0f - linear);
            if (line.entryAnimation == "fade") {
                state.opacity *= eased;
            } else if (line.entryAnimation == "slide_in") {
                state.opacity *= eased;
                const float direction = line.lane == 0 ? -1.0f : 1.0f;
                state.dx += direction * (1.0f - eased)
                    * std::max(line.style.fontSize * 0.9f, 36.0f);
            } else if (line.entryAnimation == "rise") {
                state.opacity *= eased;
                state.dy += (1.0f - eased)
                    * std::max(line.style.fontSize * 0.35f, 18.0f);
            }
        }
        state.opacity = std::clamp(state.opacity, 0.0f, 1.0f);
        return state;
    };
    auto lineAnimationAt = [&](const Impl::CachedLine &line) {
        LineAnimationState state = lineEntryAnimationAt(line);
        if (line.staticOverlay || line.displayWindows.empty()) {
            return state;
        }
        const DisplayWindow &window = line.displayWindows.front();
        const auto progress = [](int elapsedMs, int durationMs) {
            if (durationMs <= 0) {
                return 1.0f;
            }
            return std::clamp(
                static_cast<float>(elapsedMs) / static_cast<float>(durationMs),
                0.0f,
                1.0f
            );
        };
        if (line.exitAnimation != "none" && line.exitDurationMs > 0) {
            const float linear = progress(window.endMs - tMs, line.exitDurationMs);
            const float eased = linear * linear;
            if (line.exitAnimation == "fade") {
                state.opacity *= eased;
            } else if (line.exitAnimation == "slide_out") {
                state.opacity *= eased;
                const float direction = line.lane == 0 ? -1.0f : 1.0f;
                state.dx += direction * (1.0f - eased)
                    * std::max(line.style.fontSize * 0.9f, 36.0f);
            } else if (line.exitAnimation == "rise") {
                state.opacity *= eased;
                state.dy -= (1.0f - eased)
                    * std::max(line.style.fontSize * 0.35f, 18.0f);
            }
        }
        state.opacity = std::clamp(state.opacity, 0.0f, 1.0f);
        return state;
    };
    std::vector<const Impl::CachedLine *> activeLines;
    for (const Impl::CachedLine &candidate : impl_->lines) {
        const bool resolvedWindowVisible = !candidate.displayWindows.empty()
            && std::any_of(
                candidate.displayWindows.begin(), candidate.displayWindows.end(),
                [&](const DisplayWindow &window) {
                    return window.endMs > window.startMs
                        && tMs >= window.startMs
                        && tMs < window.endMs;
                }
            );
        const bool visible = candidate.staticOverlay
            ? overlayOpacityAt(candidate) > 0.0f
            : (!candidate.displayWindows.empty() ? resolvedWindowVisible : (
                tMs >= candidate.startMs - std::max(baseStyle.leadInMs, 0)
                && tMs < candidate.endMs + std::max(baseStyle.tailMs, 0)
            ));
        // 退场粒子尾奏（2026-10 分离口径）：显示窗已结束但退场粒子仍在
        // 标准寿命内——保留进 activeLines，由行循环的 particleExitTail
        // 分支仅画粒子（文字已隐）。
        bool exitTailBursts = false;
        if (
            !visible
            && !candidate.staticOverlay
            && !candidate.bursts.empty()
            && !candidate.style.vertical
        ) {
            const std::string &exitAnim = candidate.exitAnimation;
            if (
                exitAnim == "sparkle" || exitAnim == "ripple"
                || exitAnim == "note" || exitAnim == "heart"
                || exitAnim == "flame" || exitAnim == "petal"
                || exitAnim == "snow" || exitAnim == "snow_solid"
                || exitAnim == "feather" || exitAnim == "lightning"
                || std::any_of(candidate.bursts.begin(), candidate.bursts.end(),
                    [](const ParticleBurst &burst) { return burst.lifeMinMs > 0; })
            ) {
                for (const ParticleBurst &burst : candidate.bursts) {
                    if (tMs >= burst.startMs && tMs < burst.endMs) {
                        exitTailBursts = true;
                        break;
                    }
                }
            }
        }
        // 入场粒子预演（2026-10-22 分离口径）：显示窗尚未开始，但下落风格
        // 入场 burst 已整体前移 20% 寿命发射——保留进 activeLines，由行
        // 循环的 particleEntryPrelude 分支仅画粒子（文字仍按原窗口渐显）。
        bool entryPreludeBursts = false;
        if (
            !visible
            && !candidate.staticOverlay
            && !candidate.bursts.empty()
            && !candidate.style.vertical
            && !candidate.displayWindows.empty()
        ) {
            const int lead = fallEntryLeadMs(candidate.entryAnimation);
            const int windowStart = candidate.displayWindows.front().startMs;
            if (lead > 0 && tMs < windowStart
                && tMs >= windowStart - lead - 100) {
                for (const ParticleBurst &burst : candidate.bursts) {
                    if (burst.sweep > 0 && tMs >= burst.startMs
                        && tMs < burst.endMs) {
                        entryPreludeBursts = true;
                        break;
                    }
                }
            }
        }
        if (visible || exitTailBursts || entryPreludeBursts) {
            const bool sourceLineAlreadyActive = std::any_of(
                activeLines.begin(), activeLines.end(),
                [&](const Impl::CachedLine *line) {
                    return line->sourceIndex == candidate.sourceIndex
                        && line->sourceLineIndex == candidate.sourceLineIndex;
                }
            );
            if (!sourceLineAlreadyActive) {
                activeLines.push_back(&candidate);
            }
        }
    }
    std::stable_sort(
        activeLines.begin(), activeLines.end(),
        [](const Impl::CachedLine *left, const Impl::CachedLine *right) {
            return left->compositeOrder < right->compositeOrder;
        }
    );
    frameDiagnostics.animationLayoutMs += elapsedMs(renderStart);
    bool renderedAnyLine = false;
    std::vector<std::pair<int, int>> readbackIntervals;
    D2D1_MATRIX_3X2_F realizationBaseTransform =
        D2D1::Matrix3x2F::Identity();
    bool sharedInstanceTransformActive = false;
    const auto restoreRealizationBaseTransform = [&]() {
        if (sharedInstanceTransformActive) {
            context->SetTransform(realizationBaseTransform);
            sharedInstanceTransformActive = false;
        }
    };
    const auto pushAxisAlignedClip = [&] (
        const D2D1_RECT_F &rect,
        D2D1_ANTIALIAS_MODE antialiasMode
    ) {
        restoreRealizationBaseTransform();
        count(frameDiagnostics.layerPush);
        context->PushAxisAlignedClip(rect, antialiasMode);
    };
    const auto drawCountedStroke = [&] (
        ID2D1Geometry *geometry,
        ID2D1Brush *brush,
        float width,
        bool secondStroke
    ) {
        restoreRealizationBaseTransform();
        const auto start = Clock::now();
        context->DrawGeometry(geometry, brush, width);
        frameDiagnostics.strokeMs += elapsedMs(start);
        count(
            secondStroke
                ? frameDiagnostics.stroke2Draw
                : frameDiagnostics.strokeDraw
        );
    };
    const auto fillCountedStroke = [&] (
        ID2D1Geometry *geometry,
        ID2D1Brush *brush,
        bool secondStroke
    ) {
        restoreRealizationBaseTransform();
        const auto start = Clock::now();
        context->FillGeometry(geometry, brush);
        frameDiagnostics.strokeMs += elapsedMs(start);
        count(
            secondStroke
                ? frameDiagnostics.stroke2Draw
                : frameDiagnostics.strokeDraw
        );
    };
    const auto drawSharedRealization = [&] (
        ID2D1GeometryRealization *realization,
        ID2D1Brush *brush,
        const D2D1_MATRIX_3X2_F &instanceTransform
    ) {
        const bool identity = instanceTransform._11 == 1.0f
            && instanceTransform._12 == 0.0f
            && instanceTransform._21 == 0.0f
            && instanceTransform._22 == 1.0f
            && instanceTransform._31 == 0.0f
            && instanceTransform._32 == 0.0f;
        if (identity) {
            restoreRealizationBaseTransform();
            impl_->realizationContext->DrawGeometryRealization(
                realization, brush
            );
            return;
        }
        context->SetTransform(instanceTransform * realizationBaseTransform);
        sharedInstanceTransformActive = true;
        impl_->realizationContext->DrawGeometryRealization(realization, brush);
    };
    // Snapshot the frame-wide path once. The pool waits for all followers and
    // prewarmers before opening the gate; publication rejects raw frames that
    // finish after that transition. Never infer this flag from hit counters:
    // empty frames and animated geometry can legitimately have no hits.
    const bool realizationReady = realizationPathReady();
    frameDiagnostics.realizationPathReady = realizationReady;
    frameDiagnostics.realizationGeneration = impl_->realizationGeneration;
    const auto fillWithRealization = [&] (
        ID2D1GeometryRealization *realization,
        ID2D1Geometry *geometry,
        ID2D1Brush *brush,
        const D2D1_MATRIX_3X2_F &instanceTransform,
        bool eligible
    ) {
        if (eligible && realizationReady && realization != nullptr) {
            drawSharedRealization(realization, brush, instanceTransform);
            count(frameDiagnostics.realizationHit);
            return;
        }
        if (realizationReady && eligible) {
            count(frameDiagnostics.realizationMiss);
        }
        restoreRealizationBaseTransform();
        context->FillGeometry(geometry, brush);
    };
    const auto strokeWithRealization = [&] (
        ID2D1GeometryRealization *realization,
        ID2D1Geometry *geometry,
        ID2D1Brush *brush,
        float width,
        bool secondStroke,
        const D2D1_MATRIX_3X2_F &instanceTransform,
        bool eligible
    ) {
        const auto start = Clock::now();
        if (eligible && realizationReady && realization != nullptr) {
            drawSharedRealization(realization, brush, instanceTransform);
            count(frameDiagnostics.realizationHit);
        } else {
            if (realizationReady && eligible) {
                count(frameDiagnostics.realizationMiss);
            }
            restoreRealizationBaseTransform();
            context->DrawGeometry(geometry, brush, width);
        }
        frameDiagnostics.strokeMs += elapsedMs(start);
        count(
            secondStroke
                ? frameDiagnostics.stroke2Draw
                : frameDiagnostics.strokeDraw
        );
    };
    const auto fillStrokeWithRealization = [&] (
        ID2D1GeometryRealization *realization,
        ID2D1Geometry *geometry,
        ID2D1Brush *brush,
        bool secondStroke,
        const D2D1_MATRIX_3X2_F &instanceTransform,
        bool eligible
    ) {
        const auto start = Clock::now();
        fillWithRealization(
            realization, geometry, brush, instanceTransform, eligible
        );
        frameDiagnostics.strokeMs += elapsedMs(start);
        count(
            secondStroke
                ? frameDiagnostics.stroke2Draw
                : frameDiagnostics.strokeDraw
        );
    };
    // Shared inline-content contract. Anchoring reserves offset-free cells;
    // visual consumers include user offsets, but never blink/animation state.
    const auto hasInlineVolume = [](const Impl::CachedLine &line) {
        const auto &style = line.style;
        const bool enabled = style.volumeEnabled
            || (style.litEnabled && style.litStyle == "volume");
        const int duration = style.volumeEnabled
            ? style.volumeDurationMs - std::max(style.volumeWaitingTimeMs, 0)
            : style.signalsDurationMs - std::max(style.litWaitingTimeMs, 0);
        return enabled && !style.vertical && line.volumeHead && duration > 0;
    };
    const auto lineContentBounds = [&](const Impl::CachedLine &line) {
        auto bounds = line.fillBounds;
        bounds.top = -(line.ascent > 0.0f ? line.ascent : line.laneFontAscent);
        bounds.bottom = line.descent > 0.0f ? line.descent : line.laneFontDescent;
        if (hasInlineVolume(line)) {
            const auto geometry = volumeSignalGeometry(line.style);
            const float left = line.style.volumeOffsetX - geometry.groupWidth;
            const float centerY = (bounds.top + bounds.bottom) * 0.5f
                + line.style.volumeOffsetY;
            bounds.left = std::min(bounds.left, left);
            bounds.right = std::max(bounds.right, left + geometry.groupWidth);
            bounds.top = std::min(bounds.top, centerY - geometry.size * 0.5f
                - geometry.strokeExtent);
            bounds.bottom = std::max(bounds.bottom, centerY + geometry.size * 0.5f
                + geometry.strokeExtent);
        }
        return bounds;
    };
    const auto lineBandAnchorBounds = [&](const Impl::CachedLine &line) {
        const auto content = lineContentBounds(line);
        // Inline volume bars stay on the old content box: the band must keep
        // covering the bars, and the bars already extend the box.
        if (hasInlineVolume(line) || !line.hasTextInk) {
            return content;
        }
        const float pad = std::max(line.maxVisualPad, 0.0f);
        const D2D1_RECT_F visual = D2D1::RectF(
            line.textInkBounds.left - pad,
            line.textInkBounds.top - pad,
            line.textInkBounds.right + pad,
            line.textInkBounds.bottom + pad
        );
        // Flat ink (a line of "ー"/punctuation) would collapse the band to a
        // thin strip; fall back to the font box in that case.
        const float contentH = content.bottom - content.top;
        if (contentH > 0.0f
            && (visual.bottom - visual.top) < contentH * 0.5f) {
            return content;
        }
        return visual;
    };
    const auto lineAnchorBounds = [&](const Impl::CachedLine &line) {
        auto bounds = line.bounds;
        if (line.outlinedLineSpan) {
            bounds.left = line.outlinedLineSpan->first;
            bounds.right = line.outlinedLineSpan->second;
        } else if (!line.style.vertical) {
            if (line.style.layoutSemantics == "n3_1074") {
                bounds = line.fillBounds;
                for (const auto &ruby : line.rubies) {
                    for (const auto &unit : ruby.chars) {
                        bounds.left = std::min(bounds.left, unit.layoutLeft);
                        bounds.right = std::max(bounds.right, unit.layoutRight);
                    }
                }
            } else {
                // Legacy line placement historically anchors the main glyphs
                // only, so authored upper Ruby keeps its established position.
                // Generated lower readings, however, are render-only text that
                // the Painter's line_total_width already unions into the line
                // box; excluding them here would right-align a legacy line by
                // its main text and clip the lower overhang off-canvas in the
                // GPU preview/export.  Union the lower units only.
                for (const auto &ruby : line.rubies) {
                    if (!ruby.lower) {
                        continue;
                    }
                    for (const auto &unit : ruby.chars) {
                        bounds.left = std::min(bounds.left, unit.layoutLeft);
                        bounds.right = std::max(bounds.right, unit.layoutRight);
                    }
                }
            }
        }
        if (hasInlineVolume(line)) {
            bounds.left = std::min(bounds.left, -volumeSignalGeometry(line.style).groupWidth);
            bounds.right = std::max(bounds.right, 0.0f);
        }
        return bounds;
    };
    // ---- 行背景带：整帧预扫，先于所有文字 ----
    // 上下留白可以远大于行距（预设 26/26，用户可拉到 110/120），若随行绘制，
    // 后画的下一行带子会盖住上一行的字。这里在行循环之前一次铺完带子，再走
    // 原来的行循环画字；入场位移/淡出取同一份 lineAnimationAt，带子和它的
    // 那一句同步动。镜像 Painter 的 _paint_line_bands。
    bool frameCleared = false;
    if (scene.lineBand.enabled
        && !scene.style.vertical
        && impl_->lineBandImage.bitmap != nullptr) {
        const LineBandStyle &band = scene.lineBand;
        // 行盒偏移：与行循环里的对齐/firstBaseline 同口径（带子按文本盒
        // 对齐，背景与正文使用同一个完整行盒）。
        const auto bandOffsetAt = [&](
            const Impl::CachedLine &line,
            const LineAnimationState &animation,
            float placementOffsetX,
            float placementOffsetY
        ) {
            const TextStyle &style = line.style;
            const bool n3Layout = style.layoutSemantics == "n3_1074";
            const auto anchor = lineAnchorBounds(line);
            const float lyricLeft = anchor.left;
            const float lyricRight = anchor.right;
            float dx = (
                static_cast<float>(scene.width) - (lyricRight - lyricLeft)
            ) * 0.5f - lyricLeft + style.centerOffsetX;
            if (style.alignment == "left") {
                dx = style.horizontalMargin - lyricLeft;
            } else if (style.alignment == "right") {
                dx = static_cast<float>(scene.width)
                    - style.horizontalMargin - lyricRight;
            }
            dx += style.layoutOffsetX + animation.dx;
            if (style.dualLineLayout
                && style.smartHorizontal != "none"
                && style.alignment != "center"
                && line.pageIndex >= 0) {
                const auto layoutWidth = [&](const Impl::CachedLine &candidate) {
                    const auto bounds = lineAnchorBounds(candidate);
                    return std::max(bounds.right - bounds.left, 1.0f);
                };
                const auto firstCharFontSize = [&](
                    const Impl::CachedLine &candidate
                ) {
                    if (!candidate.chars.empty()) {
                        const int styleIndex = candidate.chars.front().styleIndex;
                        if (styleIndex >= 0
                            && styleIndex < static_cast<int>(
                                scene.charStyles.size()
                            )) {
                            return std::max(
                                scene.charStyles[static_cast<std::size_t>(
                                    styleIndex
                                )].fontSize,
                                1.0f
                            );
                        }
                    }
                    return std::max(candidate.style.fontSize, 1.0f);
                };
                const float ownWidth = layoutWidth(line);
                const float ownFontSize = firstCharFontSize(line);
                float smartDx = 0.0f;
                if (style.smartHorizontal == "center_position") {
                    const float threshold = std::floor(
                        static_cast<float>(scene.width) * 0.5f
                        + ownFontSize * 0.5f
                        - ownWidth
                    );
                    if (threshold > style.horizontalMargin) {
                        if (style.alignment == "right") {
                            const float currentLeft = static_cast<float>(scene.width)
                                - style.horizontalMargin - ownWidth;
                            smartDx = std::floor(
                                static_cast<float>(scene.width) * 0.5f
                                - ownFontSize * 0.5f
                            ) - currentLeft;
                        } else {
                            smartDx = threshold - style.horizontalMargin;
                        }
                    }
                } else if (style.smartHorizontal == "equal_margins") {
                    float maxLeft = 0.0f;
                    float maxCenter = 0.0f;
                    float maxRight = 0.0f;
                    float pageHeadFontSize = style.fontSize;
                    bool foundPageHead = false;
                    for (const Impl::CachedLine &candidate : impl_->lines) {
                        if (candidate.sourceIndex != line.sourceIndex
                            || candidate.pageIndex != line.pageIndex) {
                            continue;
                        }
                        if (!foundPageHead) {
                            pageHeadFontSize = firstCharFontSize(candidate);
                            foundPageHead = true;
                        }
                        const float width = layoutWidth(candidate);
                        if (candidate.style.alignment == "right") {
                            maxRight = std::max(maxRight, width);
                        } else if (candidate.style.alignment == "center") {
                            maxCenter = std::max(maxCenter, width);
                        } else {
                            maxLeft = std::max(maxLeft, width);
                        }
                    }
                    if (maxLeft > 0.0f && maxRight > 0.0f) {
                        const float slack = static_cast<float>(scene.width)
                            - style.horizontalMargin * 2.0f
                            - maxLeft - maxCenter - maxRight
                            + pageHeadFontSize;
                        if (slack > 0.0f) {
                            const float halfSlack = std::floor(slack * 0.5f);
                            smartDx = style.alignment == "right"
                                ? -halfSlack
                                : halfSlack;
                        }
                    }
                }
                dx += smartDx;
            }
            dx += style.laneOffsetX + placementOffsetX;
            const float mainHeight = n3Layout
                ? line.n3DrawHeight
                : line.legacyLaneHeight;
            const float descent = n3Layout
                ? line.n3Descent
                : line.legacyLaneDescent;
            const float ascent = mainHeight - descent;
            const int lanes = style.dualLineLayout
                ? std::max(style.laneCount, 1)
                : 1;
            const float rubyExtra = n3Layout
                ? 0.0f
                : std::max(
                    style.rubyGap + style.rubyFontSize
                        + std::max(style.rubyStrokeWidth, 0.0f),
                    0.0f
                );
            const float step = mainHeight + style.lineGap;
            float firstBaseline = static_cast<float>(scene.height)
                - style.bottomMargin - descent
                - step * static_cast<float>(lanes - 1);
            if (style.verticalPosition == "top") {
                firstBaseline = style.bottomMargin + rubyExtra + ascent;
            } else if (style.verticalPosition == "center") {
                const float totalHeight = mainHeight * static_cast<float>(lanes)
                    + style.lineGap * static_cast<float>(lanes - 1);
                firstBaseline = (
                    static_cast<float>(scene.height) - totalHeight
                ) * 0.5f + ascent + style.centerOffsetY;
            }
            if (line.resolvedBaselineY.has_value()) {
                firstBaseline = *line.resolvedBaselineY - step * static_cast<float>(line.lane);
            } else if (line.annotationBaselineY.has_value()) {
                firstBaseline = *line.annotationBaselineY - step * static_cast<float>(line.lane);
            }
            const float dy = firstBaseline
                + step * static_cast<float>(line.lane)
                + animation.dy + style.layoutOffsetY + placementOffsetY;
            return D2D1::Point2F(dx, dy);
        };
        struct BandGroup {
            int sourceIndex = 0;
            int sourceLineIndex = 0;
            int pageIndex = -1;
            D2D1_RECT_F rect{};
            bool hasRect = false;
            float opacity = 1.0f;
        };
        std::vector<BandGroup> groups;
        for (const Impl::CachedLine *line : activeLines) {
            if (line == nullptr || line->staticOverlay || line->style.vertical) {
                continue;
            }
            float placementOffsetX = 0.0f;
            float placementOffsetY = 0.0f;
            for (const PlacementWindow &window : line->placementWindows) {
                if (tMs >= window.startMs && tMs < window.endMs) {
                    placementOffsetX = window.offsetX;
                    placementOffsetY = window.offsetY;
                    break;
                }
            }
            const LineAnimationState animation = lineAnimationAt(*line);
            float opacity = std::clamp(animation.opacity, 0.0f, 1.0f);
            if (opacity <= 0.0f) {
                continue;
            }
            // 带子的可见窗与正文一致：退场尾奏 / 入场预演只有粒子，带子必须
            // 跟着正文一起消失/出现（2026-10-23 用户口径）。
            if (!line->displayWindows.empty()) {
                const DisplayWindow &window = line->displayWindows.front();
                if (window.endMs > window.startMs
                    && (tMs < window.startMs || tMs > window.endMs)) {
                    continue;
                }
                // 逐字/几何特效（雪、花瓣、粒子等）没有行级透明度曲线，
                // 正文靠逐字过渡出现/消失；带子按同一过渡窗口整体淡入淡出
                // ——不加额外粒子，只跟同一风格（用户口径）。
                const auto eased = [](float progress) {
                    const float p = std::clamp(progress, 0.0f, 1.0f);
                    return p * p * (3.0f - 2.0f * p);
                };
                const bool lineLevelEntry = line->entryAnimation == "fade"
                    || line->entryAnimation == "slide_in"
                    || line->entryAnimation == "rise";
                if (!lineLevelEntry && line->entryAnimation != "none"
                    && window.endMs > window.startMs) {
                    const int entryMs = line->entryDurationMs > 0
                        ? line->entryDurationMs
                        : 600;
                    opacity *= eased(
                        static_cast<float>(tMs - window.startMs)
                        / static_cast<float>(std::max(entryMs, 1))
                    );
                }
                const bool lineLevelExit = line->exitAnimation == "fade"
                    || line->exitAnimation == "slide_out"
                    || line->exitAnimation == "rise";
                if (!lineLevelExit && line->exitAnimation != "none"
                    && window.endMs > window.startMs) {
                    const int exitMs = line->exitDurationMs > 0
                        ? line->exitDurationMs
                        : 600;
                    opacity *= eased(
                        static_cast<float>(window.endMs - tMs)
                        / static_cast<float>(std::max(exitMs, 1))
                    );
                }
                if (opacity <= 0.0f) {
                    continue;
                }
            }
            const D2D1_POINT_2F offset = bandOffsetAt(
                *line, animation, placementOffsetX, placementOffsetY
            );
            // 四边距锚点 = 可见主文字盒（主字形墨迹 + 描边外扩），扁平行
            // 回退字体 ascent/descent。镜像 Painter 的 _band_anchor_rect。
            const auto content = lineBandAnchorBounds(*line);
            float topRef = content.top;
            if (band.includeRuby) {
                for (const Impl::CachedRuby &ruby : line->rubies) {
                    // 注音盒顶（em 盒顶，非墨迹）：空盒退回布局盒。
                    const bool hasBox = ruby.fillBounds.right > ruby.fillBounds.left
                        && ruby.fillBounds.bottom > ruby.fillBounds.top;
                    const float rubyTop = hasBox
                        ? ruby.fillBounds.top
                        : ruby.bounds.top;
                    topRef = std::min(topRef, rubyTop);
                }
            }
            const D2D1_RECT_F entryRect = D2D1::RectF(
                content.left + offset.x - band.padLeft,
                topRef + offset.y - band.padTop + band.offsetY,
                content.right + offset.x + band.padRight,
                content.bottom + offset.y + band.padBottom + band.offsetY
            );
            auto found = std::find_if(
                groups.begin(),
                groups.end(),
                [&](const BandGroup &group) {
                    return group.sourceIndex == line->sourceIndex
                        && group.sourceLineIndex == line->sourceLineIndex
                        && group.pageIndex == line->pageIndex;
                }
            );
            if (found == groups.end()) {
                BandGroup group;
                group.sourceIndex = line->sourceIndex;
                group.sourceLineIndex = line->sourceLineIndex;
                group.pageIndex = line->pageIndex;
                group.rect = entryRect;
                group.hasRect = true;
                group.opacity = opacity;
                groups.push_back(group);
            } else if (found->hasRect) {
                found->rect = D2D1::RectF(
                    std::min(found->rect.left, entryRect.left),
                    std::min(found->rect.top, entryRect.top),
                    std::max(found->rect.right, entryRect.right),
                    std::max(found->rect.bottom, entryRect.bottom)
                );
                found->opacity = std::max(found->opacity, opacity);
            }
        }
        ID2D1Bitmap1 *bandBitmap = impl_->lineBandImage.bitmap.Get();
        const D2D1_SIZE_F imageSize = bandBitmap->GetSize();
        const auto drawBandPiece = [&](
            ID2D1Bitmap1 *bitmap,
            const D2D1_RECT_F &dest,
            float opacity,
            const D2D1_RECT_F &source
        ) {
            if (dest.right - dest.left <= 0.0f
                || dest.bottom - dest.top <= 0.0f
                || source.right - source.left <= 0.0f
                || source.bottom - source.top <= 0.0f) {
                return;
            }
            context->DrawBitmap(
                bitmap,
                &dest,
                opacity,
                D2D1_BITMAP_INTERPOLATION_MODE_LINEAR,
                &source
            );
        };
        const float imageWidth = imageSize.width;
        const float imageHeight = imageSize.height;
        // 动图逐帧效果：在带子 BeginDraw 之前按当前帧重建三张效果位图
        // （方法内部只做 CPU 读像素 + CreateBitmap，不需要 BeginDraw）。
        int bandAnimFrame = -1;
        if (!impl_->lineBandImage.animFrames.empty()) {
            const auto &delays = impl_->lineBandImage.animDelaysMs;
            int totalMs = 0;
            for (int delay : delays) {
                totalMs += delay;
            }
            bandAnimFrame = 0;
            if (totalMs > 0) {
                int position = static_cast<int>(tMs % totalMs);
                if (position < 0) {
                    position += totalMs;
                }
                int cumulative = 0;
                for (std::size_t i = 0; i < delays.size(); ++i) {
                    cumulative += delays[i];
                    bandAnimFrame = static_cast<int>(i);
                    if (position < cumulative) {
                        break;
                    }
                }
            }
        }
        // 带子自己的一次绘制会话（SetTarget + BeginDraw ... EndDraw）。
        // 保存并恢复原目标：否则后续 pass（粒子等）会在错误的 target 上
        // BeginDraw，报 EndDraw(particle only) WRONG_STATE。
        Microsoft::WRL::ComPtr<ID2D1Image> previousBandTarget;
        context->GetTarget(previousBandTarget.GetAddressOf());
        context->SetTarget(targetBitmap);
        context->BeginDraw();
        // 本帧由带子先清一次底色：行循环里首个可见行不再重复 Clear。
        context->Clear(D2D1::ColorF(0.0f, 0.0f));
        frameCleared = true;
        checkHr(context->EndDraw(), "ID2D1DeviceContext::EndDraw(band clear)", device_);
        if (imageWidth > 0.0f && imageHeight > 0.0f) {
        const auto drawLayer = [&](
            ID2D1Bitmap1 *bitmap,
            ID2D1Bitmap1 *midStrip,
            const D2D1_RECT_F &rect,
            float opacity
        ) {
            if (bitmap == nullptr) {
                return;
            }
            const float width = rect.right - rect.left;
            const float height = rect.bottom - rect.top;
            if (width <= 0.0f || height <= 0.0f || opacity <= 0.0f) {
                return;
            }
            const D2D1_SIZE_F layerSize = bitmap->GetSize();
            const float imageWidth = layerSize.width;
            const float imageHeight = layerSize.height;
            if (imageWidth <= 0.0f || imageHeight <= 0.0f) {
                return;
            }
            const D2D1_RECT_F imageRect = D2D1::RectF(
                0.0f, 0.0f, imageWidth, imageHeight
            );
                if (band.fillMode == "repeat") {
                    const float scale = height / imageHeight;
                    const float tileWidth = imageWidth * scale;
                    if (tileWidth <= 0.5f) {
                        drawBandPiece(bitmap, rect, opacity, imageRect);
                        return;
                    }
                    float x = rect.left;
                    while (x < rect.right - 0.5f) {
                        const float tileRight = std::min(
                            x + tileWidth, rect.right
                        );
                        drawBandPiece(bitmap, 
                            D2D1::RectF(x, rect.top, tileRight, rect.bottom),
                            opacity,
                            D2D1::RectF(
                                0.0f, 0.0f, (tileRight - x) / scale, imageHeight
                            )
                        );
                        x += tileWidth;
                    }
                } else if (band.fillMode == "cover") {
                    const float scale = std::max(
                        width / imageWidth, height / imageHeight
                    );
                    const float sourceWidth = std::min(
                        width / scale, imageWidth
                    );
                    const float sourceHeight = std::min(
                        height / scale, imageHeight
                    );
                    drawBandPiece(bitmap, 
                        rect,
                        opacity,
                        D2D1::RectF(
                            (imageWidth - sourceWidth) * 0.5f,
                            (imageHeight - sourceHeight) * 0.5f,
                            (imageWidth + sourceWidth) * 0.5f,
                            (imageHeight + sourceHeight) * 0.5f
                        )
                    );
                } else if (band.fillMode == "three_slice") {
                    float scale = height / imageHeight;
                    float leftWidth = band.capLeft * scale;
                    float rightWidth = band.capRight * scale;
                    if (leftWidth + rightWidth > width) {
                        scale = width / std::max(
                            band.capLeft + band.capRight, 1.0f
                        );
                        leftWidth = band.capLeft * scale;
                        rightWidth = band.capRight * scale;
                    }
                    if (band.capLeft > 0.0f) {
                        drawBandPiece(bitmap, 
                            D2D1::RectF(
                                rect.left, rect.top,
                                rect.left + leftWidth, rect.bottom
                            ),
                            opacity,
                            D2D1::RectF(
                                0.0f, 0.0f, band.capLeft, imageHeight
                            )
                        );
                    }
                    if (band.capRight > 0.0f) {
                        drawBandPiece(bitmap, 
                            D2D1::RectF(
                                rect.right - rightWidth, rect.top,
                                rect.right, rect.bottom
                            ),
                            opacity,
                            D2D1::RectF(
                                imageWidth - band.capRight, 0.0f,
                                imageWidth, imageHeight
                            )
                        );
                    }
                    const float midWidth = std::max(
                        width - leftWidth - rightWidth, 0.0f
                    );
                    // 中段取图区间用**源图设计边界**（srcCap*），与端点显示宽度
                    // 解耦：端点调小只裁窄端点，不能把端点图案喂进中段重复。
                    const float sourceMidWidth = imageWidth
                        - band.srcCapLeft - band.srcCapRight;
                    if (midWidth > 0.0f && sourceMidWidth > 0.0f) {
                        const float midLeft = rect.left + leftWidth;
                        const D2D1_RECT_F midSource = D2D1::RectF(
                            band.srcCapLeft, 0.0f,
                            imageWidth - band.srcCapRight, imageHeight
                        );
                        if (band.midMode == "cover") {
                            // 中段裁切（覆盖）：中段源图等比覆盖整段，居中
                            // 裁掉溢出（与 Python _draw_slice 同口径）。
                            const float coverScale = std::max(
                                midWidth / sourceMidWidth,
                                (rect.bottom - rect.top)
                                    / std::max(imageHeight, 1.0f)
                            );
                            const float coverWidth = std::min(
                                midWidth / std::max(coverScale, 1e-6f),
                                sourceMidWidth
                            );
                            const float coverHeight = std::min(
                                (rect.bottom - rect.top)
                                    / std::max(coverScale, 1e-6f),
                                imageHeight
                            );
                            const float sourceX = band.srcCapLeft
                                + (sourceMidWidth - coverWidth) * 0.5f;
                            const float sourceY
                                = (imageHeight - coverHeight) * 0.5f;
                            drawBandPiece(bitmap,
                                D2D1::RectF(
                                    midLeft, rect.top,
                                    midLeft + midWidth, rect.bottom
                                ),
                                opacity,
                                D2D1::RectF(
                                    sourceX, sourceY,
                                    sourceX + coverWidth,
                                    sourceY + coverHeight
                                )
                            );
                        } else if (band.midMode == "stretch") {
                            drawBandPiece(bitmap, 
                                D2D1::RectF(
                                    midLeft, rect.top,
                                    midLeft + midWidth, rect.bottom
                                ),
                                opacity,
                                midSource
                            );
                        } else if (midStrip) {
                            // 中段一次取样预拼条（8192px 宽、整数像素重复）：
                            // 逐块 DrawBitmap 在每块边缘各留半像素竖线，位图
                            // 画刷 WRAP 在非整数缩放下回绕处也会断一拍。
                            const float sourceWidth = std::min(
                                midWidth / std::max(scale, 1e-6f),
                                8191.0f
                            );
                            // 必须画**预拼条本身**：条子已按源图设计边界裁剪。
                            // 误传 bitmap 会从源图 x=0 取样，把端点图案（谱号）
                            // 在中段开头再画一遍——用户实测「左侧谱号出现两遍」。
                            drawBandPiece(midStrip,
                                D2D1::RectF(
                                    midLeft, rect.top,
                                    midLeft + midWidth, rect.bottom
                                ),
                                opacity,
                                D2D1::RectF(
                                    0.0f, 0.0f, sourceWidth, imageHeight
                                )
                            );
                        } else {
                            const float tileWidth = sourceMidWidth * scale;
                            if (tileWidth <= 0.5f) {
                                drawBandPiece(bitmap, 
                                    D2D1::RectF(
                                        midLeft, rect.top,
                                        midLeft + midWidth, rect.bottom
                                    ),
                                    opacity,
                                    midSource
                                );
                            } else {
                                float x = midLeft;
                                while (x < midLeft + midWidth - 0.5f) {
                                    const float tileRight = std::min(
                                        x + tileWidth, midLeft + midWidth
                                    );
                                    drawBandPiece(bitmap, 
                                        D2D1::RectF(
                                            x, rect.top, tileRight, rect.bottom
                                        ),
                                        opacity,
                                        D2D1::RectF(
                                            band.srcCapLeft,
                                            0.0f,
                                            std::min(
                                                band.srcCapLeft
                                                    + (tileRight - x) / scale,
                                                imageWidth - band.srcCapRight
                                            ),
                                            imageHeight
                                        )
                                    );
                                    x += tileWidth;
                                }
                            }
                        }
                    }
                } else {
                    drawBandPiece(bitmap, rect, opacity, imageRect);
                }
        };
        // 防双绘：两条几乎重合的带子只画不透明度更高的那条。页面切换/布局
        // 异常时会出现两条带子横向错开十几 px（横线重合看不见，谱号和音符各
        // 画一次，表现为「左侧谱号出现两遍」）。与 CPU 预扫同口径。
        std::vector<std::pair<D2D1_RECT_F, float>> drawnBands;
        for (const BandGroup &group : groups) {
            if (!group.hasRect) {
                continue;
            }
            const D2D1_RECT_F base = group.rect;
            const float alpha = std::clamp(
                group.opacity * band.opacity, 0.0f, 1.0f
            );
            if (alpha <= 0.0f) {
                continue;
            }
            bool overlapping = false;
            for (const auto &drawn : drawnBands) {
                const D2D1_RECT_F &other = drawn.first;
                const float interW = std::min(base.right, other.right)
                    - std::max(base.left, other.left);
                const float interH = std::min(base.bottom, other.bottom)
                    - std::max(base.top, other.top);
                if (interW <= 0.0f || interH <= 0.0f) {
                    continue;
                }
                const float inter = interW * interH;
                const float smaller = std::min(
                    (base.right - base.left) * (base.bottom - base.top),
                    (other.right - other.left) * (other.bottom - other.top)
                );
                if (smaller > 0.0f && inter / smaller > 0.55f
                    && alpha <= drawn.second + 0.02f) {
                    overlapping = true;
                    break;
                }
            }
            if (overlapping) {
                continue;
            }
            drawnBands.emplace_back(base, alpha);
            auto &bandCache = impl_->lineBandImage;
            const bool animated = !bandCache.animFrames.empty();
            const auto drawSource = [&](const D2D1_RECT_F &rect, float opacity) {
                if (animated) {
                    drawLayer(bandCache.lineBitmap.Get(), nullptr, rect, opacity);
                    drawLayer(bandCache.clefBitmap.Get(), nullptr, rect, opacity);
                    drawLayer(bandCache.animFrames[bandAnimFrame].Get(), nullptr, rect, opacity);
                } else {
                    drawLayer(bandCache.bitmap.Get(), bandCache.midBitmap.Get(), rect, opacity);
                }
            };
            const bool hasEffects = band.shadow.enabled || band.glow.enabled || band.stroke.enabled;
            const float width = base.right - base.left;
            const float height = base.bottom - base.top;
            if (hasEffects && (!bandCache.animComposite
                || bandCache.animEffectFrame != bandAnimFrame
                || bandCache.effectWidth != width || bandCache.effectHeight != height)) {
                // Rasterize the actual visible layer once, including every static
                // overlay and the current GIF frame. Effects see precisely this alpha.
                const auto properties = D2D1::BitmapProperties1(
                    D2D1_BITMAP_OPTIONS_TARGET,
                    D2D1::PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED),
                    96.0f, 96.0f
                );
                checkHr(context->CreateBitmap(
                    D2D1::SizeU(static_cast<UINT32>(std::max(1.0f, std::ceil(width))),
                                static_cast<UINT32>(std::max(1.0f, std::ceil(height)))),
                    nullptr, 0, &properties, bandCache.animComposite.ReleaseAndGetAddressOf()),
                    "ID2D1DeviceContext::CreateBitmap(line band alpha)", device_);
                context->SetTarget(bandCache.animComposite.Get());
                context->SetTransform(D2D1::Matrix3x2F::Identity());
                context->BeginDraw();
                context->Clear(nullptr);
                drawSource(D2D1::RectF(0, 0, width, height), 1.0f);
                checkHr(context->EndDraw(), "ID2D1DeviceContext::EndDraw(line band alpha)", device_);
                context->SetTarget(targetBitmap);
                ensureLineBandEffects(bandCache.animComposite.Get(), height / imageHeight);
                bandCache.animEffectFrame = bandAnimFrame;
                bandCache.effectWidth = width;
                bandCache.effectHeight = height;
            }
            context->SetTarget(targetBitmap);
            context->SetTransform(viewportTransform);
            context->BeginDraw();
            const auto drawEffects = [&](bool above) {
                struct EffectDraw {
                    const LineBandStyle::Effect &style;
                    const Impl::CachedBandImage::CachedEffect &cached;
                    bool shadow;
                    bool stroke;
                };
                for (const auto &effect : {
                    EffectDraw{band.shadow, bandCache.animShadow, true, false},
                    EffectDraw{band.glow, bandCache.animGlow, false, false},
                    EffectDraw{band.stroke, bandCache.animStroke, false, true},
                }) {
                    const bool over = effect.stroke && effect.style.position != "outside";
                    if (over != above || !effect.style.enabled || !effect.cached.bitmap) {
                        continue;
                    }
                    const float pad = static_cast<float>(effect.cached.padPx);
                    const float x = base.left - pad + (effect.shadow ? effect.style.offsetX : 0.0f);
                    const float y = base.top - pad + (effect.shadow ? effect.style.offsetY : 0.0f);
                    const auto size = effect.cached.bitmap->GetSize();
                    // Already laid out: never slice or cover-crop the padded mask again.
                    context->DrawBitmap(effect.cached.bitmap.Get(),
                        D2D1::RectF(x, y, x + size.width, y + size.height), alpha);
                }
            };
            if (hasEffects) {
                drawEffects(false);
                const auto size = bandCache.animComposite->GetSize();
                context->DrawBitmap(bandCache.animComposite.Get(),
                    D2D1::RectF(base.left, base.top, base.left + size.width, base.top + size.height), alpha);
                drawEffects(true);
            } else {
                drawSource(base, alpha);
            }
            checkHr(context->EndDraw(), "ID2D1DeviceContext::EndDraw(line band)", device_);
        }
        }
        context->SetTarget(previousBandTarget.Get());
        context->SetTransform(D2D1::Matrix3x2F::Identity());
    }
    for (const Impl::CachedLine *line : activeLines) {
      if (line != nullptr && (
        !line->geometries.empty()
        || std::any_of(
            line->chars.begin(), line->chars.end(),
            [](const Impl::CachedChar &ch) { return ch.bitmapGuide.has_value(); }
        )
      )) {
        const LineAnimationState animation = lineAnimationAt(*line);
        float placementOffsetX = 0.0f;
        float placementOffsetY = 0.0f;
        for (const PlacementWindow &window : line->placementWindows) {
            if (tMs >= window.startMs && tMs < window.endMs) {
                placementOffsetX = window.offsetX;
                placementOffsetY = window.offsetY;
                break;
            }
        }
        // auto/role 档形状灯跟随行**入场**动画、退场不跟随（独立悬浮模块，
        // 镜像 Painter resolve_signal_lit_groups 的 entry-only 取值）：行
        // 透明度归零时——入场淡变起点（入场分量也归零）正文与灯组一起
        // 跳过；退场淡变终点（入场分量=1）行继续执行，正文由 alpha=0 的
        // 行级图层/逐笔刷兜底保持不可见，auto 灯画在层外按自身窗口绘制。
        // role 档（复用配色方案）与 auto 同走装饰管线，装饰源换成
        // scene.litDecorStyle 指定方案（悬空回退 auto 口径）。
        const bool litAutoDecorated = line->style.litEnabled
            && line->style.litStyle != "volume"
            && (line->style.litAppearanceMode == "auto"
                || line->style.litAppearanceMode == "role");
        // 退场粒子尾奏（2026-10 分离口径，镜像 Painter _paint_exit_particle_
        // tails）：行透明度归零后，粒子档的退场粒子可能仍按标准寿命在播。
        bool particleExitTail = false;
        if (animation.opacity <= 0.0f) {
            bool litAutoLampVisible = false;
            if (litAutoDecorated && lineEntryAnimationAt(*line).opacity > 0.0f) {
                int litGuardStartMs = line->startMs;
                int litGuardEndMs = line->endMs
                    + std::max(line->style.tailMs, 0);
                for (const DisplayWindow &window : line->displayWindows) {
                    if (tMs >= window.startMs && tMs < window.endMs) {
                        litGuardStartMs = window.startMs;
                        litGuardEndMs = window.endMs;
                        break;
                    }
                }
                const ShapeSignalState litGuardState = shapeSignalState(
                    line->startMs,
                    line->style,
                    tMs,
                    litGuardStartMs,
                    litGuardEndMs,
                    line->litHead
                );
                litAutoLampVisible =
                    litGuardState.visible && litGuardState.activeIndex >= 0;
            }
            if (!litAutoLampVisible) {
                if (!line->bursts.empty() && !line->style.vertical) {
                    const std::string &exitAnim = line->exitAnimation;
                    if (exitAnim == "sparkle" || exitAnim == "ripple"
                        || exitAnim == "note" || exitAnim == "heart"
                        || exitAnim == "flame" || exitAnim == "petal"
                        || exitAnim == "snow" || exitAnim == "snow_solid"
                        || exitAnim == "feather" || exitAnim == "lightning"
                        || std::any_of(line->bursts.begin(), line->bursts.end(),
                            [](const ParticleBurst &burst) { return burst.lifeMinMs > 0; })) {
                        for (const ParticleBurst &burst : line->bursts) {
                            if (tMs >= burst.startMs && tMs < burst.endMs) {
                                particleExitTail = true;
                                break;
                            }
                        }
                    }
                }
                if (!particleExitTail) {
                    continue;
                }
            }
        }
        // 入场粒子预演（2026-10-22，镜像 Painter _entry_particle_prelude_
        // items）：显示窗尚未开始，下落风格入场粒子已提前发射——只画
        // 粒子，文字仍按原窗口逐字渐显。
        bool particleEntryPrelude = false;
        if (
            !line->bursts.empty()
            && !line->style.vertical
            && !line->displayWindows.empty()
        ) {
            const int lead = fallEntryLeadMs(line->entryAnimation);
            const int windowStart = line->displayWindows.front().startMs;
            if (lead > 0 && tMs < windowStart
                && tMs >= windowStart - lead - 100) {
                for (const ParticleBurst &burst : line->bursts) {
                    if (burst.sweep > 0 && tMs >= burst.startMs
                        && tMs < burst.endMs) {
                        particleEntryPrelude = true;
                        break;
                    }
                }
            }
        }
        // Fade the composed line, not every brush inside it (see
        // OpacityLayerScope).  If the layer cannot be created, fall back to the
        // legacy per-brush opacity rather than dropping the line.
        OpacityLayerScope lineOpacityLayer;
        float lineAnimationOpacity = animation.opacity;
        if (lineAnimationOpacity < 1.0f
            && lineOpacityLayer.prepare(context, lineAnimationOpacity)) {
            lineAnimationOpacity = 1.0f;
        }
        const float globalOpacity = overlayOpacityAt(*line) * lineAnimationOpacity;
        const TextStyle &style = line->style;
        int noiseCoverage = 64;
        if (!line->staticOverlay && !line->displayWindows.empty()) {
            const auto window = std::find_if(line->displayWindows.begin(), line->displayWindows.end(),
                [&](const DisplayWindow &w) { return tMs >= w.startMs && tMs < w.endMs; });
            if (window != line->displayWindows.end()) {
                noiseCoverage = effects::noiseLevel(line->entryAnimation, line->exitAnimation,
                    line->entryDurationMs, line->exitDurationMs, window->startMs,
                    window->endMs, line->endMs, tMs);
            }
        }
        if (noiseCoverage == 0) {
            continue;
        }
        // Painter restores the viewport transform before drawing the title
        // overlay, so static title lines stay in screen coordinates.
        const D2D1_MATRIX_3X2_F lineViewportTransform = line->staticOverlay
            ? D2D1::Matrix3x2F::Identity()
            : viewportTransform;
        auto withViewport = [&](const D2D1_MATRIX_3X2_F &local) {
            return local * lineViewportTransform;
        };
        const auto entryTransitionWindowMs = [](int durationMs) {
            return std::clamp(durationMs, 120, 3000);
        };
        const auto maxExitTransitionStart = [](
            int lineEndMs, int displayEndMs, int durationMs
        ) {
            const int windowMs = std::clamp(durationMs, 120, 3000);
            return std::max(lineEndMs, displayEndMs - windowMs);
        };
        // 逐字过渡总闸名单：漏档位时该行不进 characterAnimationAt 的几何
        // 分支（hasCharacterTransition=false、activeCharacterTransition 恒
        // 空），出入场整行弹出无逐字渐显/渐隐——2026-10 花瓣实测踩坑，
        // 改 Python 档位清单（timing.py 集合）时必须同步这里与竖排名单。
        const auto isGeoEntry = [](const std::string &animation) {
            return animation == "tracking_in" || animation == "wave_in"
                || animation == "glow_in" || animation == "stretch_in"
                || animation == "assemble_in" || animation == "sparkle"
                || animation == "ripple" || animation == "note"
                || animation == "heart" || animation == "flame"
                || animation == "petal" || animation == "snow"
                || animation == "snow_solid" || animation == "feather"
                || animation == "lightning";
        };
        const auto isGeoExit = [](const std::string &animation) {
            return animation == "scatter_out" || animation == "converge_out"
                || animation == "glow_out" || animation == "stretch_out"
                || animation == "dissolve_out" || animation == "sparkle"
                || animation == "ripple" || animation == "note"
                || animation == "heart" || animation == "flame"
                || animation == "petal" || animation == "snow"
                || animation == "snow_solid" || animation == "feather"
                || animation == "lightning";
        };
        const auto isGeoTransition = [&](const std::string &animation) {
            return isGeoEntry(animation) || isGeoExit(animation);
        };
        const bool hasCharacterTransition = line->entryAnimation == "char_fade"
            || line->exitAnimation == "char_fade"
            || line->entryAnimation == "char_drip"
            || line->exitAnimation == "char_drip"
            || line->entryAnimation == "spin_flip"
            || line->exitAnimation == "spin_flip"
            || line->entryAnimation == "utopia"
            || line->exitAnimation == "utopia"
            || line->karaokeAnimation == "utopia"
            || isGeoTransition(line->entryAnimation)
            || isGeoTransition(line->exitAnimation);
        const bool hasUtopiaTransition = line->entryAnimation == "utopia"
            || line->exitAnimation == "utopia"
            || line->karaokeAnimation == "utopia";
        std::string activeCharacterTransition;
        int activeCharacterDirection = 0;
        if (!line->displayWindows.empty()) {
            const DisplayWindow &window = line->displayWindows.front();
            if ((line->exitAnimation == "char_fade"
                    || line->exitAnimation == "char_drip"
                    || line->exitAnimation == "spin_flip")
                && line->exitDurationMs > 0
                && tMs >= std::max(line->endMs, window.endMs - 600)) {
                activeCharacterTransition = line->exitAnimation;
                activeCharacterDirection = 1;
            } else if ((line->entryAnimation == "char_fade"
                    || line->entryAnimation == "char_drip"
                    || line->entryAnimation == "spin_flip")
                && line->entryDurationMs > 0
                && tMs <= window.startMs + 600) {
                activeCharacterTransition = line->entryAnimation;
                activeCharacterDirection = -1;
            } else if (isGeoExit(line->exitAnimation)
                && line->exitDurationMs > 0
                && tMs >= maxExitTransitionStart(
                    line->endMs, window.endMs, line->exitDurationMs
                )) {
                // 2026-09 几何特效：与 char_fade 同款 600ms 窗口；但不受
                // 时长旋钮 >0 门限制（对齐 utopia 选中即播的语义）。
                activeCharacterTransition = line->exitAnimation;
                activeCharacterDirection = 1;
            } else if (isGeoEntry(line->entryAnimation)
                && line->entryDurationMs > 0
                && tMs <= window.startMs
                    + entryTransitionWindowMs(line->entryDurationMs)) {
                activeCharacterTransition = line->entryAnimation;
                activeCharacterDirection = -1;
            }
        }
        // Painter owns one per-character transition context at a time.  Utopia
        // remains the steady-state path, but an active char fade/spin on the
        // opposite side must temporarily take precedence.
        const bool useUtopiaTransition = hasUtopiaTransition
            && activeCharacterTransition.empty();
        auto charFadeOpacityAt = [&](std::size_t charIndex) {
            if (!hasCharacterTransition || line->displayWindows.empty()) {
                return 1.0f;
            }
            const int count = std::max(static_cast<int>(line->chars.size()), 1);
            const int index = std::clamp(
                static_cast<int>(charIndex), 0, count - 1
            );
            const int delayStep = count <= 1 ? 0 : 350 / (count - 1);
            const DisplayWindow &window = line->displayWindows.front();
            if ((line->exitAnimation == "char_fade"
                    || line->exitAnimation == "char_drip"
                    || line->exitAnimation == "spin_flip")
                && line->exitDurationMs > 0) {
                const int exitStart = std::max(line->endMs, window.endMs - 600);
                if (tMs >= exitStart) {
                    const int endMs = window.endMs
                        - delayStep * (count - index - 1);
                    return std::clamp(
                        static_cast<float>(endMs - tMs) / 250.0f,
                        0.0f,
                        1.0f
                    );
                }
            }
            if ((line->entryAnimation == "char_fade"
                    || line->entryAnimation == "char_drip"
                    || line->entryAnimation == "spin_flip")
                && line->entryDurationMs > 0
                && tMs <= window.startMs + 600) {
                const int startMs = window.startMs + delayStep * index;
                return std::clamp(
                    static_cast<float>(tMs - startMs) / 250.0f,
                    0.0f,
                    1.0f
                );
            }
            return 1.0f;
        };
        const int spinDirection = activeCharacterTransition == "spin_flip"
            ? activeCharacterDirection
            : 0;
        const int dripDirection = activeCharacterTransition == "char_drip"
            ? -activeCharacterDirection
            : 0;
        auto spinMatrix = [&](float opacity, float centerX, float centerY) {
            const float clamped = std::clamp(opacity, 0.0f, 1.0f);
            if (spinDirection == 0 || clamped >= 1.0f) {
                return D2D1::Matrix3x2F::Identity();
            }
            constexpr float pi = 3.14159265358979323846f;
            const float angle = std::min(
                (pi * 0.5f) * (1.0f - clamped),
                pi * 89.0f / 180.0f
            );
            const float skew = static_cast<float>(spinDirection) * std::tan(angle);
            // QTransform: translate(center), shear(0, skew), scale(opacity),
            // translate(-center). Direct2D uses the same row-vector matrix
            // layout, so write the resulting coefficients explicitly.
            return D2D1::Matrix3x2F(
                clamped,
                clamped * skew,
                0.0f,
                clamped,
                centerX * (1.0f - clamped),
                centerY * (1.0f - clamped) - clamped * skew * centerX
            );
        };
        auto dripMatrix = [&](float progress, float pivotX) {
            const float clamped = std::clamp(progress, 0.0f, 1.0f);
            if (dripDirection == 0 || clamped >= 1.0f) {
                return D2D1::Matrix3x2F::Identity();
            }
            constexpr float pi = 3.14159265358979323846f;
            const float angle = std::min(
                (pi * 0.5f) * (1.0f - clamped),
                pi * 89.0f / 180.0f
            );
            const float skew = static_cast<float>(dripDirection) * std::tan(angle);
            // N3 pivots CharDrip at (drawWidth, 0) for intro and
            // (drawWidth, -height) for outro.  A vertical shear depends only
            // on pivot X, so both reduce to the glyph's right edge here.
            return D2D1::Matrix3x2F(
                1.0f, skew, 0.0f, 1.0f, 0.0f, -skew * pivotX
            );
        };
        struct CharacterAnimationState {
            float opacity = 1.0f;
            D2D1_MATRIX_3X2_F matrix = D2D1::Matrix3x2F::Identity();
            bool transformed = false;
            bool utopiaExit = false;
            // glow_in / glow_out 的弥散光晕（多级描边；画在主文字之下）。
            float glowAlpha = 0.0f;
            float glowRadiusEm = 0.0f;
        };
        auto utopiaFollowingDoneAt = [&](std::size_t charIndex) {
            const int count = static_cast<int>(line->chars.size());
            int index = std::clamp(static_cast<int>(charIndex), 0, count - 1);
            for (const Impl::CachedRuby &ruby : line->rubies) {
                if (ruby.lastCharIndex > ruby.firstCharIndex
                    && index >= ruby.firstCharIndex
                    && index <= ruby.lastCharIndex) {
                    index = std::clamp(ruby.lastCharIndex, 0, count - 1);
                    break;
                }
            }
            const int currentEnd = line->chars[static_cast<std::size_t>(index)].endMs;
            for (int next = index + 1; next < count; ++next) {
                const Impl::CachedChar &candidate = line->chars[
                    static_cast<std::size_t>(next)
                ];
                if (candidate.geometry != nullptr || candidate.bitmapGuide.has_value()) {
                    return currentEnd <= candidate.endMs
                        ? candidate.endMs
                        : currentEnd;
                }
            }
            return currentEnd + std::max(line->style.tailMs - 750, 0);
        };
        auto utopiaMatrix = [&](float dxValue, float dyValue, float rotation,
                                float scaleX, float scaleY,
                                float left, float baseline,
                                float centerX, float centerY) {
            // QTransform mutators pre-multiply in row-vector space. Reverse
            // the call order from _character_transform's scale-origin branch.
            return D2D1::Matrix3x2F::Translation(-centerX, -centerY)
                * D2D1::Matrix3x2F::Rotation(rotation)
                * D2D1::Matrix3x2F::Translation(
                    centerX - left, centerY - baseline
                )
                * D2D1::Matrix3x2F::Scale(scaleX, scaleY)
                * D2D1::Matrix3x2F::Translation(
                    left + dxValue, baseline + dyValue
                );
        };
        const auto wipeStartMs = [](const Impl::CachedChar &ch) {
            return ch.wipePoints.empty() ? ch.startMs : ch.wipePoints.front().timeMs;
        };
        const auto wipeEndMs = [](const Impl::CachedChar &ch) {
            return ch.wipePoints.empty() ? ch.endMs : ch.wipePoints.back().timeMs;
        };
        // 整字放大（zoom_pulse）：与 Python transitions.zoom_pulse_wipe_scale
        // 同曲线——唱字期间缓出放大到峰值（可配置 100%~200%，默认 125% =
        // 1.25×），唱字结束后 300ms 缓入缩回。缓动阶数 level（0~5，0=线性）
        // 来自 TextStyle.zoomPulseCurveLevel，峰值来自
        // TextStyle.zoomPulsePeakPct；峰值两侧导数为 0（停留感），幂用循环
        // 连乘近似避免 pow。
        const auto zoomPulseActive = [](int tMs, int startMs, int endMs) {
            constexpr int kShrinkMs = 300;
            return startMs != endMs
                && startMs < tMs
                && tMs < endMs + kShrinkMs;
        };
        const auto zoomPulsePowi = [](double base, int exponent) {
            double result = 1.0;
            for (int i = 0; i < exponent; ++i) {
                result *= base;
            }
            return result;
        };
        const auto zoomPulseScale = [&](
            int tMs, int startMs, int endMs, int curveLevel, int peakPct
        ) {
            const double peakRatio = std::clamp(peakPct, 100, 200) / 100.0;
            constexpr int kShrinkMs = 300;
            if (startMs == endMs || tMs <= startMs || tMs >= endMs + kShrinkMs) {
                return 1.0f;
            }
            const int level = std::clamp(curveLevel, 0, 5);
            if (tMs < endMs) {
                const double one = 1.0
                    - static_cast<double>(tMs - startMs)
                        / static_cast<double>(endMs - startMs);
                const double eased = level <= 0
                    ? 1.0 - one
                    : 1.0 - zoomPulsePowi(one, level);
                return static_cast<float>(1.0 + (peakRatio - 1.0) * eased);
            }
            const double q = static_cast<double>(tMs - endMs) / kShrinkMs;
            const double eased = level <= 0 ? 1.0 - q : 1.0 - zoomPulsePowi(q, level);
            return static_cast<float>(1.0 + (peakRatio - 1.0) * eased);
        };
        // 整字放大与退场并行：退场照原时间开始，缩回缩放继续乘在退场的
        // 旋转/位移/缩水上（镜像 transitions.zoom_pulse_overlay_scale）。
        const auto zoomShrinkOverlay = [&](int startMs, int endMs) {
            if (!line->zoomPulseEnabled
                || line->karaokeAnimation != "utopia"
                || !zoomPulseActive(tMs, startMs, endMs)) {
                return 1.0f;
            }
            return zoomPulseScale(
                tMs, startMs, endMs,
                line->style.zoomPulseCurveLevel,
                line->style.zoomPulsePeakPct
            );
        };
        const auto inlineGeometryAt = [&](int index, int count, float centerX) {
            const auto &window = line->displayWindows.front();
            const bool exit = activeCharacterDirection > 0;
            const int duration = exit ? line->exitDurationMs : line->entryDurationMs;
            const int start = exit
                ? maxExitTransitionStart(line->endMs, window.endMs, duration)
                : window.startMs;
            const auto bounds = lineContentBounds(*line);
            return geoCharState(activeCharacterTransition, line->style.fontSize,
                index, count, tMs, start, duration, exit, centerX,
                (bounds.left + bounds.right) * 0.5f, bounds.right > bounds.left);
        };
        auto characterAnimationAt = [&](std::size_t charIndex) {
            CharacterAnimationState state;
            if (charIndex >= line->chars.size()) {
                state.opacity = 0.0f;
                return state;
            }
            const Impl::CachedChar &ch = line->chars[charIndex];
            if (!useUtopiaTransition) {
                if (!activeCharacterTransition.empty()
                    && isGeoTransition(activeCharacterTransition)) {
                    // 2026-09 逐字几何特效（与 transitions._geo_char_state 镜像）。
                    // 退场相位置 utopiaExit：位移/旋转后的字形与水平走字带脱钩，
                    // 整字按已唱状态淡出（与 painter 的 in_utopia_exit 同口径）。
                    const int count = std::max(
                        static_cast<int>(line->chars.size()), 1
                    );
                    GeoCharState geo = inlineGeometryAt(static_cast<int>(charIndex), count, ch.pivotX);
                    if (activeCharacterDirection > 0) {
                        // 退场期间整字放大的缩回仍叠加：缩放按曲线继续，
                        // 退场位移/旋转/透明度照常。
                        const float overlay = zoomShrinkOverlay(
                            ch.startMs, ch.endMs
                        );
                        geo.scaleX *= overlay;
                        geo.scaleY *= overlay;
                    }
                    state.opacity = geo.opacity;
                    state.utopiaExit = activeCharacterDirection > 0;
                    state.glowAlpha = geo.glowAlpha;
                    state.glowRadiusEm = geo.glowRadiusEm;
                    if (geo.opacity > 0.0f) {
                        state.matrix = geoCharMatrix(
                            geo, ch.pivotX, ch.pivotY
                        );
                        state.transformed = geo.dx != 0.0f || geo.dy != 0.0f
                            || geo.rotation != 0.0f
                            || geo.scaleX != 1.0f || geo.scaleY != 1.0f;
                    }
                    return state;
                }
                const float progress = charFadeOpacityAt(charIndex);
                state.opacity = dripDirection != 0
                    ? (progress > 0.0f ? 1.0f : 0.0f)
                    : progress;
                if (dripDirection != 0) {
                    state.matrix = dripMatrix(
                        progress, ch.layoutRight
                    );
                    state.transformed = progress > 0.0f && progress < 1.0f;
                } else {
                    state.matrix = spinMatrix(progress, ch.pivotX, ch.pivotY);
                    state.transformed = spinDirection != 0 && progress < 1.0f;
                }
                if (activeCharacterDirection > 0) {
                    // 退场期间整字放大的缩回继续叠加（不重置为 1.0）。
                    const float overlay = zoomShrinkOverlay(
                        ch.startMs, ch.endMs
                    );
                    if (overlay != 1.0f) {
                        state.matrix = D2D1::Matrix3x2F::Scale(
                            overlay, overlay,
                            D2D1::Point2F(ch.pivotX, ch.pivotY)
                        ) * state.matrix;
                        state.transformed = true;
                    }
                }
                return state;
            }
            if (line->displayWindows.empty()) {
                return state;
            }
            constexpr float pi = 3.14159265358979323846f;
            const DisplayWindow &window = line->displayWindows.front();
            float dxValue = 0.0f;
            float dyValue = 0.0f;
            float rotation = 0.0f;
            float scaleX = 1.0f;
            float scaleY = 1.0f;
            if (line->entryAnimation == "utopia"
                && tMs <= window.startMs + 700) {
                const int count = std::max(static_cast<int>(line->chars.size()), 1);
                const int delayStep = count <= 1 ? 0 : 200 / (count - 1);
                const int elapsed = tMs - window.startMs
                    - delayStep * static_cast<int>(charIndex);
                if (elapsed < 0) {
                    state.opacity = 0.0f;
                    scaleX = scaleY = 0.0f;
                } else {
                    state.opacity = std::min(
                        static_cast<float>(elapsed) / 400.0f, 1.0f
                    );
                    if (elapsed < 400) {
                        scaleX = scaleY = 1.3f
                            * static_cast<float>(elapsed) / 400.0f;
                    } else if (elapsed < 500) {
                        const float remaining = static_cast<float>(500 - elapsed);
                        scaleX = scaleY = 1.0f + 0.3f * remaining / 100.0f;
                    }
                }
            } else if (line->exitAnimation == "utopia"
                && tMs > utopiaFollowingDoneAt(charIndex)) {
                const float local = std::clamp(
                    static_cast<float>(tMs - utopiaFollowingDoneAt(charIndex))
                        / 750.0f,
                    0.0f,
                    1.0f
                );
                state.opacity = 1.0f - local;
                state.utopiaExit = true;
                const float shrink = 1.0f - local;
                const float amplitude = static_cast<float>(scene.height) / 15.0f;
                const float xTravel = local <= 0.5f
                    ? std::sin(pi * local) * amplitude
                    : amplitude + std::sin((local - 0.5f) * pi) * amplitude;
                const float yTravel = std::sin(pi * local * 0.5f) * amplitude;
                dxValue = -xTravel;
                dyValue = yTravel;
                rotation = -180.0f * local;
                // 整字放大的缩回与 utopia 退场并行：缩放系数继续乘在
                // 退场自身的缩放/翻转上，不把最后一个字重置回原大。
                const float overlay = zoomShrinkOverlay(
                    wipeStartMs(ch), wipeEndMs(ch)
                );
                scaleX = shrink * std::cos(pi * local) * overlay;
                scaleY = shrink * overlay;
            } else if (line->karaokeAnimation == "utopia"
                && line->zoomPulseEnabled
                && zoomPulseActive(tMs, wipeStartMs(ch), wipeEndMs(ch))) {
                // 整字放大：窗口延伸到唱字结束后 300ms 的缓入缩回段；
                // intro/exit 相位在链上更早命中，退场照常接管。
                scaleX = scaleY = zoomPulseScale(
                    tMs, wipeStartMs(ch), wipeEndMs(ch),
                    line->style.zoomPulseCurveLevel,
                    line->style.zoomPulsePeakPct
                );
            } else if (line->karaokeAnimation == "utopia"
                && tMs > wipeStartMs(ch) && tMs < wipeEndMs(ch)
                && wipeStartMs(ch) != wipeEndMs(ch)) {
                const int overMs = std::min(
                    static_cast<int>((wipeEndMs(ch) - wipeStartMs(ch)) * 0.25f), 100
                );
                if (overMs > 0) {
                    const int peakMs = wipeStartMs(ch) + overMs;
                    const float progress = tMs <= peakMs
                        ? static_cast<float>(tMs - wipeStartMs(ch))
                            / static_cast<float>(overMs)
                        : static_cast<float>(wipeEndMs(ch) - tMs)
                            / static_cast<float>(std::max(wipeEndMs(ch) - peakMs, 1));
                    scaleX = scaleY = 1.0f
                        + 0.15f * std::clamp(progress, 0.0f, 1.0f);
                }
            }
            if (state.opacity <= 0.0f) {
                return state;
            }
            state.matrix = line->zoomPulseEnabled
                ? utopiaMatrix(
                    dxValue, dyValue, rotation, scaleX, scaleY,
                    ch.pivotX, ch.pivotY, ch.pivotX, ch.pivotY
                )
                : utopiaMatrix(
                    dxValue, dyValue, rotation, scaleX, scaleY,
                    ch.layoutLeft, 0.0f, ch.pivotX, ch.pivotY
                );
            state.transformed = dxValue != 0.0f || dyValue != 0.0f
                || rotation != 0.0f || scaleX != 1.0f || scaleY != 1.0f;
            return state;
        };
        auto characterOpacityAt = [&](std::size_t charIndex) {
            return characterAnimationAt(charIndex).opacity;
        };
        auto rubyUnitAnimationAt = [&](const Impl::CachedRuby &ruby,
                                       std::size_t unitIndex) {
            CharacterAnimationState state;
            if (!useUtopiaTransition) {
                if (!activeCharacterTransition.empty()
                    && isGeoTransition(activeCharacterTransition)) {
                    // 注音单元跟随其基础字符的几何变换（与 painter 的
                    // _paint_ruby_text_units... 同口径：transition 用基础字 index）。
                    const int count = std::max(
                        static_cast<int>(line->chars.size()), 1
                    );
                    const int staggerIndex = std::clamp(
                        std::max(ruby.transitionCharIndex, 0), 0, count - 1
                    );
                    const Impl::CachedChar &baseChar = line->chars[
                        static_cast<std::size_t>(staggerIndex)
                    ];
                    GeoCharState geo = inlineGeometryAt(staggerIndex, count, baseChar.pivotX);
                    if (activeCharacterDirection > 0) {
                        const float overlay = zoomShrinkOverlay(
                            baseChar.startMs, baseChar.endMs
                        );
                        geo.scaleX *= overlay;
                        geo.scaleY *= overlay;
                    }
                    state.opacity = geo.opacity;
                    state.utopiaExit = activeCharacterDirection > 0;
                    if (geo.opacity > 0.0f && unitIndex < ruby.chars.size()) {
                        const Impl::CachedChar &unit = ruby.chars[unitIndex];
                        state.matrix = geoCharMatrix(
                            geo, unit.pivotX, unit.pivotY
                        );
                        state.transformed = geo.dx != 0.0f || geo.dy != 0.0f
                            || geo.rotation != 0.0f
                            || geo.scaleX != 1.0f || geo.scaleY != 1.0f;
                    }
                    return state;
                }
                const std::size_t transitionIndex = static_cast<std::size_t>(
                    std::max(ruby.transitionCharIndex, 0)
                );
                const float progress = charFadeOpacityAt(transitionIndex);
                state.opacity = dripDirection != 0
                    ? (progress > 0.0f ? 1.0f : 0.0f)
                    : progress;
                if (dripDirection != 0) {
                    const float pivotX = unitIndex < ruby.chars.size()
                        ? ruby.chars[unitIndex].layoutRight
                        : ruby.bounds.right;
                    state.matrix = dripMatrix(progress, pivotX);
                    state.transformed = progress > 0.0f && progress < 1.0f;
                } else {
                    // N3 spins a ruby run as one visual unit. Keep that
                    // established pivot while sharing the same animation
                    // classification as the main glyphs.
                    state.matrix = spinMatrix(progress, ruby.pivotX, ruby.pivotY);
                    state.transformed = spinDirection != 0 && progress < 1.0f;
                }
                if (activeCharacterDirection > 0
                    && unitIndex < ruby.chars.size()) {
                    const Impl::CachedChar &unitChar = ruby.chars[unitIndex];
                    const float overlay = zoomShrinkOverlay(
                        unitChar.startMs, unitChar.endMs
                    );
                    if (overlay != 1.0f) {
                        state.matrix = D2D1::Matrix3x2F::Scale(
                            overlay, overlay,
                            D2D1::Point2F(ruby.pivotX, ruby.pivotY)
                        ) * state.matrix;
                        state.transformed = true;
                    }
                }
                return state;
            }
            if (unitIndex >= ruby.chars.size() || line->displayWindows.empty()) {
                state.opacity = characterOpacityAt(static_cast<std::size_t>(
                    std::max(ruby.transitionCharIndex, 0)
                ));
                return state;
            }
            constexpr float pi = 3.14159265358979323846f;
            const Impl::CachedChar &unit = ruby.chars[unitIndex];
            const DisplayWindow &window = line->displayWindows.front();
            float dxValue = 0.0f;
            float dyValue = 0.0f;
            float rotation = 0.0f;
            float scaleX = 1.0f;
            float scaleY = 1.0f;
            if (line->entryAnimation == "utopia"
                && tMs <= window.startMs + 700) {
                const int count = std::max(static_cast<int>(line->chars.size()), 1);
                const int delayStep = count <= 1 ? 0 : 200 / (count - 1);
                const int staggerIndex = std::clamp(
                    ruby.firstCharIndex, 0, count - 1
                );
                const int elapsed = tMs - window.startMs
                    - delayStep * staggerIndex;
                if (elapsed < 0) {
                    state.opacity = 0.0f;
                    scaleX = scaleY = 0.0f;
                } else {
                    state.opacity = std::min(
                        static_cast<float>(elapsed) / 400.0f, 1.0f
                    );
                    if (elapsed < 400) {
                        scaleX = scaleY = 1.3f
                            * static_cast<float>(elapsed) / 400.0f;
                    } else if (elapsed < 500) {
                        scaleX = scaleY = 1.0f
                            + 0.3f * static_cast<float>(500 - elapsed) / 100.0f;
                    }
                }
            } else if (line->exitAnimation == "utopia"
                && tMs > utopiaFollowingDoneAt(static_cast<std::size_t>(std::max(
                    ruby.lastCharIndex, 0
                )))) {
                const int doneMs = utopiaFollowingDoneAt(
                    static_cast<std::size_t>(std::max(ruby.lastCharIndex, 0))
                );
                const float local = std::clamp(
                    static_cast<float>(tMs - doneMs) / 750.0f, 0.0f, 1.0f
                );
                state.opacity = 1.0f - local;
                state.utopiaExit = true;
                const float shrink = 1.0f - local;
                const float amplitude = static_cast<float>(scene.height) / 15.0f;
                const float xTravel = local <= 0.5f
                    ? std::sin(pi * local) * amplitude
                    : amplitude + std::sin((local - 0.5f) * pi) * amplitude;
                dxValue = -xTravel;
                dyValue = std::sin(pi * local * 0.5f) * amplitude;
                rotation = -180.0f * local;
                // 注音单元同样叠加整字放大的缩回（与主文字同口径）。
                const float overlay = zoomShrinkOverlay(
                    unit.startMs, unit.endMs
                );
                scaleX = shrink * std::cos(pi * local) * overlay;
                scaleY = shrink * overlay;
            } else if (line->karaokeAnimation == "utopia"
                && line->zoomPulseEnabled
                && zoomPulseActive(tMs, unit.startMs, unit.endMs)) {
                scaleX = scaleY = zoomPulseScale(
                    tMs, unit.startMs, unit.endMs,
                    line->style.zoomPulseCurveLevel,
                    line->style.zoomPulsePeakPct
                );
            } else if (line->karaokeAnimation == "utopia"
                && tMs > unit.startMs && tMs < unit.endMs
                && unit.startMs != unit.endMs) {
                const int overMs = std::min(
                    static_cast<int>((unit.endMs - unit.startMs) * 0.25f), 100
                );
                if (overMs > 0) {
                    const int peakMs = unit.startMs + overMs;
                    const float progress = tMs <= peakMs
                        ? static_cast<float>(tMs - unit.startMs)
                            / static_cast<float>(overMs)
                        : static_cast<float>(unit.endMs - tMs)
                            / static_cast<float>(std::max(unit.endMs - peakMs, 1));
                    scaleX = scaleY = 1.0f
                        + 0.15f * std::clamp(progress, 0.0f, 1.0f);
                }
            }
            if (state.opacity <= 0.0f) {
                return state;
            }
            state.matrix = line->zoomPulseEnabled
                ? utopiaMatrix(
                    dxValue, dyValue, rotation, scaleX, scaleY,
                    unit.pivotX, unit.pivotY, unit.pivotX, unit.pivotY
                )
                : utopiaMatrix(
                    dxValue, dyValue, rotation, scaleX, scaleY,
                    unit.layoutLeft, ruby.baselineOffset,
                    unit.pivotX, unit.pivotY
                );
            state.transformed = dxValue != 0.0f || dyValue != 0.0f
                || rotation != 0.0f || scaleX != 1.0f || scaleY != 1.0f;
            return state;
        };
        auto rubyFadeOpacityAt = [&](const Impl::CachedRuby &ruby) {
            return characterOpacityAt(static_cast<std::size_t>(std::max(
                ruby.transitionCharIndex, 0
            )));
        };
        auto rubyUnitOpacityAt = [&](const Impl::CachedRuby &ruby,
                                     std::size_t unitIndex) {
            return rubyUnitAnimationAt(ruby, unitIndex).opacity;
        };
        if (hasCharacterTransition) {
            float maxOpacity = 0.0f;
            for (std::size_t index = 0; index < line->chars.size(); ++index) {
                maxOpacity = std::max(maxOpacity, characterOpacityAt(index));
            }
            if (maxOpacity <= 0.0f) {
                // 拼接/辉光类特效存在「字形未显、只有粒子/光晕」的阶段
                //（assemble 抵达前、glow 出生时 core 透明度为 0），此时
                // 仍需渲染整行的粒子与辉光，不能按「无可见字符」跳过。
                const bool lineHasBursts = !line->bursts.empty();
                const bool lineHasGlowHalo =
                    line->entryAnimation == "glow_in"
                    || line->entryAnimation == "stretch_in"
                    || line->exitAnimation == "glow_out"
                    || line->exitAnimation == "stretch_out";
                if (!lineHasBursts && !lineHasGlowHalo) {
                    continue;
                }
            }
        }
        const auto geometryStart = Clock::now();
        std::vector<Microsoft::WRL::ComPtr<ID2D1Geometry>> frameCharGeometries(
            line->chars.size()
        );
        std::vector<Microsoft::WRL::ComPtr<ID2D1Geometry>> frameProtectedGeometries(
            line->chars.size()
        );
        std::vector<Microsoft::WRL::ComPtr<ID2D1Geometry>> frameStrokeGeometries(
            line->chars.size()
        );
        std::vector<Microsoft::WRL::ComPtr<ID2D1Geometry>> frameStroke2Geometries(
            line->chars.size()
        );
        for (std::size_t index = 0; index < line->chars.size(); ++index) {
            const Impl::CachedChar &ch = line->chars[index];
            const CharacterAnimationState charAnimation = characterAnimationAt(index);
            const float opacity = charAnimation.opacity;
            if (!ch.geometry || opacity <= 0.0f) {
                continue;
            }
            if (!charAnimation.transformed) {
                frameCharGeometries[index] = ch.geometry;
                frameProtectedGeometries[index] = ch.protectedStrokeGeometry;
                frameStrokeGeometries[index] = ch.strokeGeometry;
                frameStroke2Geometries[index] = ch.stroke2Geometry;
                continue;
            }
            const D2D1_MATRIX_3X2_F matrix = charAnimation.matrix;
            Microsoft::WRL::ComPtr<ID2D1TransformedGeometry> transformed;
            checkHr(
                device_.d2dFactory()->CreateTransformedGeometry(
                    ch.geometry.Get(), &matrix,
                    transformed.ReleaseAndGetAddressOf()
                ),
                "ID2D1Factory::CreateTransformedGeometry(spin character)",
                device_
            );
            count(frameDiagnostics.geometryCreatedDynamic);
            frameCharGeometries[index] = transformed;
            if (ch.protectedStrokeGeometry) {
                Microsoft::WRL::ComPtr<ID2D1TransformedGeometry>
                    transformedProtected;
                checkHr(
                    device_.d2dFactory()->CreateTransformedGeometry(
                        ch.protectedStrokeGeometry.Get(), &matrix,
                        transformedProtected.ReleaseAndGetAddressOf()
                    ),
                    "ID2D1Factory::CreateTransformedGeometry(spin protected stroke)",
                    device_
                );
                count(frameDiagnostics.geometryCreatedDynamic);
                frameProtectedGeometries[index] = transformedProtected;
            }
            auto transformStroke = [&](ID2D1Geometry *source,
                                       Microsoft::WRL::ComPtr<ID2D1Geometry> &target,
                                       const char *operation) {
                if (source == nullptr) {
                    return;
                }
                Microsoft::WRL::ComPtr<ID2D1TransformedGeometry> transformedStroke;
                checkHr(
                    device_.d2dFactory()->CreateTransformedGeometry(
                        source, &matrix,
                        transformedStroke.ReleaseAndGetAddressOf()
                    ),
                    operation,
                    device_
                );
                count(frameDiagnostics.geometryCreatedDynamic);
                target = transformedStroke;
            };
            // 矢量字形在 direct-stroke 模式下也携带预展开轮廓
            //（configure 端填充），动画帧同样走变换包装 + 轮廓填充。
            if (!impl_->dynamicDirectStrokeEnabled
                || ch.strokeGeometry != nullptr
                || ch.stroke2Geometry != nullptr) {
                transformStroke(
                    ch.strokeGeometry.Get(), frameStrokeGeometries[index],
                    "ID2D1Factory::CreateTransformedGeometry(dynamic stroke)"
                );
                transformStroke(
                    ch.stroke2Geometry.Get(), frameStroke2Geometries[index],
                    "ID2D1Factory::CreateTransformedGeometry(dynamic stroke2)"
                );
            }
        }
        std::vector<std::vector<Microsoft::WRL::ComPtr<ID2D1Geometry>>>
            frameRubyGeometries(line->rubies.size());
        std::vector<std::vector<Microsoft::WRL::ComPtr<ID2D1Geometry>>>
            frameRubyProtectedGeometries(line->rubies.size());
        std::vector<std::vector<Microsoft::WRL::ComPtr<ID2D1Geometry>>>
            frameRubyStrokeGeometries(line->rubies.size());
        std::vector<std::vector<Microsoft::WRL::ComPtr<ID2D1Geometry>>>
            frameRubyStroke2Geometries(line->rubies.size());
        for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
            const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
            float maxRubyOpacity = 0.0f;
            for (std::size_t index = 0; index < ruby.geometries.size(); ++index) {
                maxRubyOpacity = std::max(
                    maxRubyOpacity,
                    rubyUnitAnimationAt(ruby, index).opacity
                );
            }
            if (maxRubyOpacity <= 0.0f) {
                continue;
            }
            frameRubyGeometries[rubyIndex].resize(ruby.geometries.size());
            frameRubyProtectedGeometries[rubyIndex].resize(
                ruby.protectedStrokeGeometries.size()
            );
            frameRubyStrokeGeometries[rubyIndex].resize(ruby.strokeGeometries.size());
            frameRubyStroke2Geometries[rubyIndex].resize(ruby.stroke2Geometries.size());
            for (std::size_t index = 0; index < ruby.geometries.size(); ++index) {
                const CharacterAnimationState rubyAnimation =
                    rubyUnitAnimationAt(ruby, index);
                if (rubyAnimation.opacity <= 0.0f) {
                    continue;
                }
                const D2D1_MATRIX_3X2_F matrix = rubyAnimation.matrix;
                if (!rubyAnimation.transformed) {
                    frameRubyGeometries[rubyIndex][index] = ruby.geometries[index];
                    if (index < ruby.protectedStrokeGeometries.size()) {
                        frameRubyProtectedGeometries[rubyIndex][index]
                            = ruby.protectedStrokeGeometries[index];
                    }
                    if (index < ruby.strokeGeometries.size()) {
                        frameRubyStrokeGeometries[rubyIndex][index]
                            = ruby.strokeGeometries[index];
                    }
                    if (index < ruby.stroke2Geometries.size()) {
                        frameRubyStroke2Geometries[rubyIndex][index]
                            = ruby.stroke2Geometries[index];
                    }
                } else {
                    Microsoft::WRL::ComPtr<ID2D1TransformedGeometry> transformed;
                    checkHr(
                        device_.d2dFactory()->CreateTransformedGeometry(
                            ruby.geometries[index].Get(), &matrix,
                            transformed.ReleaseAndGetAddressOf()
                        ),
                        "ID2D1Factory::CreateTransformedGeometry(spin ruby)",
                        device_
                    );
                    count(frameDiagnostics.geometryCreatedDynamic);
                    frameRubyGeometries[rubyIndex][index] = transformed;
                    if (index < ruby.protectedStrokeGeometries.size()
                        && ruby.protectedStrokeGeometries[index]) {
                        Microsoft::WRL::ComPtr<ID2D1TransformedGeometry>
                            transformedProtected;
                        checkHr(
                            device_.d2dFactory()->CreateTransformedGeometry(
                                ruby.protectedStrokeGeometries[index].Get(), &matrix,
                                transformedProtected.ReleaseAndGetAddressOf()
                            ),
                            "ID2D1Factory::CreateTransformedGeometry(spin ruby protected stroke)",
                            device_
                        );
                        count(frameDiagnostics.geometryCreatedDynamic);
                        frameRubyProtectedGeometries[rubyIndex][index]
                            = transformedProtected;
                    }
                    auto transformRubyStroke = [&] (
                        ID2D1Geometry *source,
                        Microsoft::WRL::ComPtr<ID2D1Geometry> &target,
                        const char *operation
                    ) {
                        if (source == nullptr) {
                            return;
                        }
                        Microsoft::WRL::ComPtr<ID2D1TransformedGeometry> transformedStroke;
                        checkHr(
                            device_.d2dFactory()->CreateTransformedGeometry(
                                source, &matrix,
                                transformedStroke.ReleaseAndGetAddressOf()
                            ),
                            operation,
                            device_
                        );
                        count(frameDiagnostics.geometryCreatedDynamic);
                        target = transformedStroke;
                    };
                    if (!impl_->dynamicDirectStrokeEnabled
                        && index < ruby.strokeGeometries.size()) {
                        transformRubyStroke(
                            ruby.strokeGeometries[index].Get(),
                            frameRubyStrokeGeometries[rubyIndex][index],
                            "ID2D1Factory::CreateTransformedGeometry(spin ruby stroke)"
                        );
                    }
                    // The outside-only ruby ring must follow the glyph even
                    // in direct-stroke mode; falling back to DrawGeometry
                    // would tint translucent bodies only during animation.
                    const bool hasOuterRing = index < ruby.chars.size()
                        && ruby.chars[index].stroke2Outline != nullptr;
                    if ((!impl_->dynamicDirectStrokeEnabled || hasOuterRing)
                        && index < ruby.stroke2Geometries.size()) {
                        transformRubyStroke(
                            ruby.stroke2Geometries[index].Get(),
                            frameRubyStroke2Geometries[rubyIndex][index],
                            "ID2D1Factory::CreateTransformedGeometry(spin ruby stroke2)"
                        );
                    }
                }
            }
        }
        frameDiagnostics.geometryMs += elapsedMs(geometryStart);
        auto charGeometryAt = [&](std::size_t index) -> ID2D1Geometry * {
            return index < frameCharGeometries.size()
                ? frameCharGeometries[index].Get()
                : nullptr;
        };
        auto protectedGeometryAt = [&](std::size_t index) -> ID2D1Geometry * {
            return index < frameProtectedGeometries.size()
                ? frameProtectedGeometries[index].Get()
                : nullptr;
        };
        auto strokeGeometryAt = [&](std::size_t index) -> ID2D1Geometry * {
            return index < frameStrokeGeometries.size()
                ? frameStrokeGeometries[index].Get()
                : nullptr;
        };
        auto stroke2GeometryAt = [&](std::size_t index) -> ID2D1Geometry * {
            return index < frameStroke2Geometries.size()
                ? frameStroke2Geometries[index].Get()
                : nullptr;
        };
        auto rubyGeometryAt = [&](
            std::size_t rubyIndex, std::size_t geometryIndex
        ) -> ID2D1Geometry * {
            return rubyIndex < frameRubyGeometries.size()
                && geometryIndex < frameRubyGeometries[rubyIndex].size()
                ? frameRubyGeometries[rubyIndex][geometryIndex].Get()
                : nullptr;
        };
        auto rubyProtectedGeometryAt = [&](
            std::size_t rubyIndex, std::size_t geometryIndex
        ) -> ID2D1Geometry * {
            return rubyIndex < frameRubyProtectedGeometries.size()
                && geometryIndex < frameRubyProtectedGeometries[rubyIndex].size()
                ? frameRubyProtectedGeometries[rubyIndex][geometryIndex].Get()
                : nullptr;
        };
        auto rubyStrokeGeometryAt = [&] (
            std::size_t rubyIndex, std::size_t geometryIndex
        ) -> ID2D1Geometry * {
            return rubyIndex < frameRubyStrokeGeometries.size()
                && geometryIndex < frameRubyStrokeGeometries[rubyIndex].size()
                ? frameRubyStrokeGeometries[rubyIndex][geometryIndex].Get()
                : nullptr;
        };
        auto rubyStroke2GeometryAt = [&] (
            std::size_t rubyIndex, std::size_t geometryIndex
        ) -> ID2D1Geometry * {
            return rubyIndex < frameRubyStroke2Geometries.size()
                && geometryIndex < frameRubyStroke2Geometries[rubyIndex].size()
                ? frameRubyStroke2Geometries[rubyIndex][geometryIndex].Get()
                : nullptr;
        };
        // A character/ruby unit counts as "transformed" only on frames where
        // its animation matrix is non-identity.
        auto charTransformedAt = [&](std::size_t index) {
            return characterAnimationAt(index).transformed;
        };
        // N3's Utopia override substitutes the transformed geometry while
        // DrawOneLineDecorBlur is building the shared work bitmap, then blurs
        // that combined line once. Keep the dedicated blur-then-transform
        // layers for the other character animations, but never split Utopia
        // between two glow representations.
        // 纯透明度类逐字过渡（char_fade / 粒子出入场 / 拼接·消散）自身不改变
        // 字形几何：退场期间出现的 transformed 只可能来自与退场并行的整字
        // 放大叠加。这类字符必须留在编组源（源用逐帧变换后的几何），否则
        // 会同时被编组排除、又没有逐字 glow 兜底，行尾光晕直接消失。
        const bool opacityOnlyTransitionGroupsGlow =
            activeCharacterTransition == "char_fade"
            || activeCharacterTransition == "assemble_in"
            || activeCharacterTransition == "dissolve_out"
            || activeCharacterTransition == "sparkle"
            || activeCharacterTransition == "ripple"
            || activeCharacterTransition == "note"
            || activeCharacterTransition == "heart"
            || activeCharacterTransition == "petal"
            || activeCharacterTransition == "snow"
            || activeCharacterTransition == "snow_solid"
            || activeCharacterTransition == "feather"
            || activeCharacterTransition == "lightning";
        auto charUsesGroupedGlowAt = [&](std::size_t index) {
            return opacityOnlyTransitionGroupsGlow
                || useUtopiaTransition
                || !charTransformedAt(index);
        };
        auto rubyUnitTransformed = [&](const Impl::CachedRuby &ruby,
                                       std::size_t unitIndex) {
            return rubyUnitAnimationAt(ruby, unitIndex).transformed;
        };
        auto rubyUnitUsesGroupedGlowAt = [&](const Impl::CachedRuby &ruby,
                                             std::size_t unitIndex) {
            return opacityOnlyTransitionGroupsGlow
                || useUtopiaTransition
                || !rubyUnitTransformed(ruby, unitIndex);
        };
        const auto expandedRect = [](const D2D1_RECT_F &rect, float amount) {
            return D2D1::RectF(
                rect.left - amount, rect.top - amount,
                rect.right + amount, rect.bottom + amount
            );
        };
        const auto unionRect = [](const D2D1_RECT_F &a, const D2D1_RECT_F &b) {
            return D2D1::RectF(
                std::min(a.left, b.left), std::min(a.top, b.top),
                std::max(a.right, b.right), std::max(a.bottom, b.bottom)
            );
        };
        int displayEndMs = line->endMs + std::max(style.tailMs, 0);
        for (const DisplayWindow &window : line->displayWindows) {
            if (tMs >= window.startMs && tMs < window.endMs) {
                displayEndMs = window.endMs;
                break;
            }
        }
        int displayStartMs = line->startMs;
        for (const DisplayWindow &window : line->displayWindows) {
            if (tMs >= window.startMs && tMs < window.endMs) {
                displayStartMs = window.startMs;
                displayEndMs = window.endMs;
                break;
            }
        }
        // Per-module host gates (Python 特效行开关): bars and shape lamps
        // each follow their own volume_head / lit_head line flag.
        const VolumeSignalState signalState = volumeSignalState(
            line->startMs, style, tMs, displayStartMs, displayEndMs,
            line->volumeHead
        );
        const VolumeSignalGeometry signalGeometry = volumeSignalGeometry(style);
        const ShapeSignalState shapeState = shapeSignalState(
            line->startMs, style, tMs, displayStartMs, displayEndMs,
            line->litHead
        );
        const ShapeSignalGeometry shapeGeometry = shapeSignalGeometry(style);
        const bool independentVolume = style.volumeEnabled;
        const bool legacyVolume = style.litEnabled && style.litStyle == "volume";
        // auto/role 外观模式：柱体走主文字装饰管线（渐变/描边/二重描边/
        // 发光/阴影/整字放大），与 Painter 的 _draw_volume_decorated_group
        // 同口径；role 档装饰源换成 scene.volumeDecorStyle 指定方案。
        const bool volumeAutoDecorated = independentVolume
            && (style.volumeAppearanceMode == "auto"
                || style.volumeAppearanceMode == "role");
        // 闪烁段把柱组（含发光合成）收进不透明图层、出层时整体乘 alpha
        // （镜像 Painter 的离屏合成，与行级 lineOpacityLayer 同一模式）：
        // 发光的多 pass 叠加（浓度语义）必须发生在乘 alpha 之前，否则
        // 发光环比柱体褪色慢，明灭中段会残留一根"空心柱"残影。图层创建
        // 失败时回退旧的逐笔刷乘法（flashBrushAlpha 保留闪烁分量）。
        OpacityLayerScope volumeFlashLayer;
        const bool volumeFlashLayerActive = signalState.opacity > 0.0f
            && signalState.opacity < 1.0f
            && volumeFlashLayer.prepare(context, signalState.opacity);
        const float flashBrushAlpha = volumeFlashLayerActive
            ? 1.0f
            : signalState.opacity;
        // 装饰源样式（auto 档）：段首行第一个有几何字符的角色方案；首个
        // 有几何字符无角色（styleIndex=-1，无 roleLabel 的普通字符不进
        // charStyles 表）→ **行样式并停止扫描**——镜像 Painter「取第一个
        // 非空白字符的 role，None 落行样式」的首字符口径。继续向后扫会
        // 错跟后续角色（主唱无标签 + 尾部和声的常见排布，2026-10 修复：
        // 旧实现要求 styleIndex>=0 会跳过行首无角色字符取到和声方案，
        // 与 Painter/正文首字不一致）。
        // role 档（复用配色方案）：装饰源换成 scene 级按名解析的固定方案
        // （悬空 nullopt 时维持 auto 扫描，两端同一回退口径）。
        // 指示灯与音量柱各持一份来源、各自独立回落首字符扫描：auto 档的
        // 灯不得借用音量柱 role 档的方案（双模块同开时互相串色，镜像
        // Painter 按模块独立解析 bar_style 的口径）。
        const auto firstCharDecorStyle = [&]() -> const TextStyle & {
            for (const Impl::CachedChar &ch : line->chars) {
                if (ch.geometry != nullptr || ch.bitmapGuide.has_value()) {
                    if (ch.styleIndex < 0
                        || ch.styleIndex
                            >= static_cast<int>(scene.charStyles.size())) {
                        return style;
                    }
                    return scene.charStyles[
                        static_cast<std::size_t>(ch.styleIndex)];
                }
            }
            return style;
        };
        const TextStyle &barDecor =
            (style.volumeAppearanceMode == "role"
                && scene.volumeDecorStyle.has_value())
            ? *scene.volumeDecorStyle
            : firstCharDecorStyle();
        const float volumeDecorScale = barDecor.fontSize > 0.0f
            ? signalGeometry.size / barDecor.fontSize
            : 1.0f;
        const float volumeDecorStrokeWidth = std::min(
            std::max(barDecor.strokeWidth * volumeDecorScale, 0.0f),
            std::floor(signalGeometry.columnWidth * 0.5f)
        );
        const float volumeDecorStroke2Width = std::min(
            std::max(barDecor.stroke2Width * volumeDecorScale, 0.0f),
            std::floor(signalGeometry.columnWidth * 0.5f)
        );
        // auto/role 档形状灯装饰参数：独立于柱体解析（auto 悬空/未选方案
        // 都回落首字符扫描，不借用柱体的 role 档方案）。缩放与上限（半个
        // 灯宽）口径镜像 Painter 的 _draw_lit_decorated_group。
        const TextStyle &litDecor =
            (style.litAppearanceMode == "role"
                && scene.litDecorStyle.has_value())
            ? *scene.litDecorStyle
            : firstCharDecorStyle();
        const float litDecorScale = litDecor.fontSize > 0.0f
            ? shapeGeometry.size / litDecor.fontSize
            : 1.0f;
        const float litDecorStrokeWidth = std::min(
            std::max(litDecor.strokeWidth * litDecorScale, 0.0f),
            std::floor(shapeGeometry.size * 0.5f)
        );
        const float litDecorStroke2Width = std::min(
            std::max(litDecor.stroke2Width * litDecorScale, 0.0f),
            std::floor(shapeGeometry.size * 0.5f)
        );
        // 整字放大：与音量柱同 gate（utopia 走字 + zoomPulse 开启），
        // 熄灭灯在自身倒计时窗口内放大-缩回。
        const bool litZoomPulse = litAutoDecorated
            && line->karaokeAnimation == "utopia"
            && line->zoomPulseEnabled;
        // 柱体逐字入退场动画：镜像 Painter 的
        // volume_bar_transition_states —— 同一行、同一显示窗口，柱
        // index 走字符交错公式（count = 柱数）。utopia 退场文字按
        // 「后一字唱完」逐字离场，柱体不演唱，done 时刻均匀铺在演唱
        // 窗口 [startMs, endMs] 上保持同节奏。柱以中心为轴（文字的
        // utopia/drip 用字框角轴），两端都用中心轴即保持一致。
        struct BarAnimationState {
            float opacity = 1.0f;
            float glowAlpha = 0.0f;
            float glowRadiusEm = 0.0f;
            D2D1::Matrix3x2F matrix = D2D1::Matrix3x2F::Identity();
        };
        const int barCount = signalGeometry.count;
        const bool hasBarCharFadeExit
            = (line->exitAnimation == "char_fade"
                || line->exitAnimation == "char_drip"
                || line->exitAnimation == "spin_flip")
            && line->exitDurationMs > 0;
        const bool hasBarCharFadeEntry
            = (line->entryAnimation == "char_fade"
                || line->entryAnimation == "char_drip"
                || line->entryAnimation == "spin_flip")
            && line->entryDurationMs > 0;
        const bool hasBarUtopia
            = (line->entryAnimation == "utopia"
                || line->exitAnimation == "utopia");
        const int barWindowStartMs = line->displayWindows.empty()
            ? line->startMs
            : line->displayWindows.front().startMs;
        auto barCharFadeProgress = [&](int index, int count, bool entryOnly) {
            const int delayStep = count <= 1 ? 0 : 350 / (count - 1);
            if (line->displayWindows.empty()) {
                return 1.0f;
            }
            const DisplayWindow &window = line->displayWindows.front();
            if (!entryOnly && hasBarCharFadeExit) {
                const int exitStart = std::max(
                    line->endMs, window.endMs - 600
                );
                if (tMs >= exitStart) {
                    const int endMs = window.endMs
                        - delayStep * (count - index - 1);
                    return std::clamp(
                        static_cast<float>(endMs - tMs) / 250.0f,
                        0.0f,
                        1.0f
                    );
                }
            }
            if (hasBarCharFadeEntry && tMs <= window.startMs + 600) {
                const int startMs = window.startMs + delayStep * index;
                return std::clamp(
                    static_cast<float>(tMs - startMs) / 250.0f,
                    0.0f,
                    1.0f
                );
            }
            return 1.0f;
        };
        auto barCenteredMatrix = [&](
            float dx, float dy, float rotation,
            float scaleX, float scaleY, float skewY,
            float cx, float cy
        ) {
            // Painter character_transform 无 scale-origin 分支的逐项
            // 镜像。QTransform 的 translate/rotate/... 是前乘（坐标
            // 系语义），因此最终矩阵是
            // T(−c)·Scale·Shear·Rotate·T(c+dx)（行向量布局，D2D 的
            // operator* 组合顺序与矩阵积一致）。
            D2D1::Matrix3x2F matrix = D2D1::Matrix3x2F::Translation(
                -cx, -cy
            );
            if (scaleX != 1.0f || scaleY != 1.0f) {
                matrix = matrix * D2D1::Matrix3x2F::Scale(scaleX, scaleY);
            }
            if (skewY != 0.0f) {
                matrix = matrix * D2D1::Matrix3x2F(
                    1.0f, skewY, 0.0f, 1.0f, 0.0f, 0.0f
                );
            }
            if (rotation != 0.0f) {
                matrix = matrix * D2D1::Matrix3x2F::Rotation(rotation);
            }
            matrix = matrix * D2D1::Matrix3x2F::Translation(
                cx + dx, cy + dy
            );
            return matrix;
        };
        auto signalAnimationAt = [&](int index, float cx, float cy, int count, bool entryOnly) {
            BarAnimationState state;
            if (!entryOnly && !(independentVolume || legacyVolume)) {
                return state;
            }
            count = std::max(count, 1);
            std::string effect = activeCharacterTransition;
            int transitionDirection = activeCharacterDirection;
            if (entryOnly) {
                effect.clear();
                transitionDirection = -1;
                const bool classic = line->entryAnimation == "char_fade"
                    || line->entryAnimation == "char_drip" || line->entryAnimation == "spin_flip";
                const int windowMs = classic ? 600 : entryTransitionWindowMs(line->entryDurationMs);
                if (line->entryDurationMs > 0 && tMs <= barWindowStartMs + windowMs
                    && (classic || isGeoTransition(line->entryAnimation))) {
                    effect = line->entryAnimation;
                }
            }
            if (!effect.empty()
                && isGeoTransition(effect)) {
                const auto geo = entryOnly
                    ? geoCharState(effect, line->style.fontSize, index, count, tMs,
                        barWindowStartMs, line->entryDurationMs, false, 0.0f, 0.0f, false)
                    : inlineGeometryAt(index, count, cx);
                state.opacity = geo.opacity;
                state.glowAlpha = geo.glowAlpha;
                state.glowRadiusEm = geo.glowRadiusEm;
                state.matrix = barCenteredMatrix(geo.dx, geo.dy, geo.rotation,
                    geo.scaleX, geo.scaleY, 0.0f, cx, cy);
                return state;
            }
            if (effect == "char_fade"
                || effect == "char_drip"
                || effect == "spin_flip") {
                const float progress = barCharFadeProgress(index, count, entryOnly);
                if (progress <= 0.0f) {
                    state.opacity = 0.0f;
                    return state;
                }
                constexpr float pi = 3.14159265358979323846f;
                const float clamped = std::clamp(progress, 0.0f, 1.0f);
                const float angle = std::min(
                    (pi * 0.5f) * (1.0f - clamped),
                    pi * 89.0f / 180.0f
                );
                const float skew = std::tan(angle);
                if (effect == "spin_flip") {
                    state.opacity = progress;
                    const float direction = static_cast<float>(
                        transitionDirection
                    );
                    state.matrix = barCenteredMatrix(
                        0.0f, 0.0f, 0.0f,
                        clamped, clamped, direction * skew,
                        cx, cy
                    );
                } else if (effect == "char_drip") {
                    state.opacity = 1.0f;
                    const float direction = -static_cast<float>(
                        transitionDirection
                    );
                    state.matrix = barCenteredMatrix(
                        0.0f, 0.0f, 0.0f,
                        1.0f, 1.0f, direction * skew,
                        cx, cy
                    );
                } else {
                    state.opacity = progress;
                }
                return state;
            }
            if (hasBarUtopia) {
                constexpr float pi = 3.14159265358979323846f;
                if (line->entryAnimation == "utopia"
                    && tMs <= barWindowStartMs + 700) {
                    const int delayStep = count <= 1
                        ? 0
                        : 200 / (count - 1);
                    const int elapsed = tMs - barWindowStartMs
                        - delayStep * index;
                    if (elapsed < 0) {
                        state.opacity = 0.0f;
                        return state;
                    }
                    state.opacity = std::min(
                        static_cast<float>(elapsed) / 400.0f, 1.0f
                    );
                    float scale = 1.0f;
                    if (elapsed < 400) {
                        scale = 1.3f * static_cast<float>(elapsed) / 400.0f;
                    } else if (elapsed < 500) {
                        const float remaining = static_cast<float>(500 - elapsed);
                        scale = 1.0f + 0.3f * remaining / 100.0f;
                    }
                    state.matrix = barCenteredMatrix(
                        0.0f, 0.0f, 0.0f, scale, scale, 0.0f, cx, cy
                    );
                    return state;
                }
                if (!entryOnly && line->exitAnimation == "utopia") {
                    const int span = std::max(line->endMs - line->startMs, 0);
                    const int doneMs = line->startMs + static_cast<int>(
                        static_cast<float>(span * index)
                            / static_cast<float>(std::max(count - 1, 1))
                    );
                    if (tMs > doneMs) {
                        const float local = std::clamp(
                            static_cast<float>(tMs - doneMs) / 750.0f,
                            0.0f,
                            1.0f
                        );
                        state.opacity = 1.0f - local;
                        if (state.opacity <= 0.0f) {
                            return state;
                        }
                        const float shrink = 1.0f - local;
                        const float amplitude = static_cast<float>(scene.height) / 15.0f;
                        const float xTravel = local <= 0.5f
                            ? std::sin(pi * local) * amplitude
                            : amplitude + std::sin((local - 0.5f) * pi) * amplitude;
                        const float yTravel = std::sin(pi * local * 0.5f) * amplitude;
                        state.matrix = barCenteredMatrix(
                            -xTravel, yTravel, -180.0f * local,
                            shrink * std::cos(pi * local), shrink, 0.0f,
                            cx, cy
                        );
                        return state;
                    }
                }
            }
            return state;
        };
        const auto barAnimationAt = [&](int index, float cx, float cy) {
            return signalAnimationAt(index, cx, cy, barCount, false);
        };
        const auto lampEntryAt = [&](int index, float cx, float cy) {
            return signalAnimationAt(index, cx, cy, shapeGeometry.count, true);
        };
        // auto 档柱体发光层：源位图在最终批次前烘好（含每柱动画透明度），
        // 模糊后于柱体绘制点套柱动画矩阵合成（blur-then-transform，与
        // 文字变换柱的发光同语义，镜像 Painter 每柱 paint_glow_path）。
        struct VolumeBarGlowLayer {
            ID2D1Bitmap1 *source = nullptr;
            ID2D1Effect *blur = nullptr;
            std::vector<int> sigmas;
            D2D1_RECT_F layerRect{};
            int barIndex = 0;
        };
        std::vector<VolumeBarGlowLayer> volumeBarGlowLayers;
        // auto 档形状灯发光层：与柱体同结构，逐灯一枚（全程走字后配色）。
        std::vector<VolumeBarGlowLayer> litGlowLayers;
        const int signalActiveDuration = std::max(
            (independentVolume ? style.volumeDurationMs : style.signalsDurationMs)
                - std::max(independentVolume ? style.volumeWaitingTimeMs : style.litWaitingTimeMs, 0), 0);
        const int signalEndMs = line->startMs
            + (independentVolume ? style.volumeTimeOffsetMs : style.litTimeOffsetMs);
        const bool signalLayoutActive = hasInlineVolume(*line);
        const auto anchorBounds = lineAnchorBounds(*line);
        const float unionLeft = anchorBounds.left;
        const float unionRight = anchorBounds.right;
        const bool n3Layout = style.layoutSemantics == "n3_1074";
        // Shape lamps ride above the text start, so they reserve no horizontal
        // room: the Painter keeps their span outside the anchored union and
        // lets them overhang freely at their offset.
        auto alignedDx = [&](float left, float right) {
            const float inkWidth = right - left;
            float value = (static_cast<float>(scene.width) - inkWidth) * 0.5f
                - left + style.centerOffsetX;
            if (style.alignment == "left") {
                value = style.horizontalMargin - left;
            } else if (style.alignment == "right") {
                value = static_cast<float>(scene.width) - style.horizontalMargin - right;
            }
            if (!style.vertical) {
                value += style.layoutOffsetX;
            }
            return value + animation.dx;
        };
        // 正文与音量柱共用同一 union 盒对齐（Sayatoo 对齐完整 LineDrawingData）。
        // 行内混排行（角色标签）此前按歌词盒单独锚定，柱体仍按 union 放置，
        // 居中对齐下柱体会右侵 groupWidth/2 压住正文——与 Painter 侧同修。
        float dx = alignedDx(unionLeft, unionRight) + placementOffsetX;
        float signalDx = alignedDx(unionLeft, unionRight) + placementOffsetX;
        // 形状灯悬浮在文字实际起点上：跟随文字变换（音量柱 union 生效时
        // 文字已被右移），而不是按无音量柱的歌词盒单独对齐——这与 Painter
        // 双模块时 text_x + lit_offset_x 的锚定语义一致。
        float shapeDx = dx;
        // N3 applies SmartHorizon after ordinary lane alignment.  Page ids
        // come from the same assign_lanes result used by the Painter oracle,
        // so invisible siblings still contribute to page-wide width maxima.
        // SmartHorizon is not part of the N3-only layout semantics: the layout
        // tab offers it for every project, so legacy styles take it as well.
        if (!style.vertical
            && style.dualLineLayout
            && style.smartHorizontal != "none"
            && style.alignment != "center"
            && line->pageIndex >= 0) {
            const auto layoutWidth = [&](const Impl::CachedLine &candidate) {
                    const auto bounds = lineAnchorBounds(candidate);
                    return std::max(bounds.right - bounds.left, 1.0f);
                };
            const auto firstCharFontSize = [&](const Impl::CachedLine &candidate) {
                if (!candidate.chars.empty()) {
                    const int styleIndex = candidate.chars.front().styleIndex;
                    if (styleIndex >= 0
                        && styleIndex < static_cast<int>(scene.charStyles.size())) {
                        return std::max(
                            scene.charStyles[static_cast<std::size_t>(styleIndex)].fontSize,
                            1.0f
                        );
                    }
                }
                return std::max(candidate.style.fontSize, 1.0f);
            };
            // The Painter feeds the signal-union width into its smart pass for
            // the lamp line itself, so mirror that here: smart thresholds and
            // page maxima stay backend-consistent while the bars widen a line.
            const float ownWidth = signalLayoutActive
                ? std::max(unionRight - unionLeft, 1.0f)
                : layoutWidth(*line);
            const float ownFontSize = firstCharFontSize(*line);
            float smartDx = 0.0f;
            if (style.smartHorizontal == "center_position") {
                const float threshold = std::floor(
                    static_cast<float>(scene.width) * 0.5f
                    + ownFontSize * 0.5f
                    - ownWidth
                );
                if (threshold > style.horizontalMargin) {
                    if (style.alignment == "right") {
                        const float currentLeft = static_cast<float>(scene.width)
                            - style.horizontalMargin - ownWidth;
                        smartDx = std::floor(
                            static_cast<float>(scene.width) * 0.5f
                            - ownFontSize * 0.5f
                        ) - currentLeft;
                    } else {
                        smartDx = threshold - style.horizontalMargin;
                    }
                }
            } else if (style.smartHorizontal == "equal_margins") {
                float maxLeft = 0.0f;
                float maxCenter = 0.0f;
                float maxRight = 0.0f;
                float pageHeadFontSize = style.fontSize;
                bool foundPageHead = false;
                for (const Impl::CachedLine &candidate : impl_->lines) {
                    if (candidate.sourceIndex != line->sourceIndex
                        || candidate.pageIndex != line->pageIndex) {
                        continue;
                    }
                    if (!foundPageHead) {
                        pageHeadFontSize = firstCharFontSize(candidate);
                        foundPageHead = true;
                    }
                    const float width = layoutWidth(candidate);
                    if (candidate.style.alignment == "right") {
                        maxRight = std::max(maxRight, width);
                    } else if (candidate.style.alignment == "center") {
                        maxCenter = std::max(maxCenter, width);
                    } else {
                        maxLeft = std::max(maxLeft, width);
                    }
                }
                if (maxLeft > 0.0f && maxRight > 0.0f) {
                    const float slack = static_cast<float>(scene.width)
                        - style.horizontalMargin * 2.0f
                        - maxLeft - maxCenter - maxRight
                        + pageHeadFontSize;
                    if (slack > 0.0f) {
                        const float halfSlack = std::floor(slack * 0.5f);
                        smartDx = style.alignment == "right"
                            ? -halfSlack
                            : halfSlack;
                    }
                }
            }
            dx += smartDx;
            signalDx += smartDx;
            shapeDx += smartDx;
        }
        // The title is a standalone block with no lane grid to hold steady, so
        // its box comes from the glyphs it actually draws.  Sizing it from the
        // line style would let the base title scheme's font size move a title
        // that is entirely rendered with some other role scheme.  Mirrors
        // Painter's _layout_title_overlay.
        const bool ownCharBox = line->staticOverlay && line->hasN3CharBox;
        const float visualPad = n3Layout
            ? 0.0f
            : (line->hasInlineStyles
            ? line->maxVisualPad
            : std::ceil(
                (std::max(style.strokeWidth, 0.0f)
                    + std::max(style.stroke2Width, 0.0f)) * 0.5f
            ));
        // Lyric lanes are a page-level grid: Painter derives them from the style
        // alone (_fixed_line_geometry), never from what a line happens to
        // contain.  legacyLaneHeight/Descent carry exactly that style-level box,
        // so use it for every legacy lyric line, not only the ones carrying an
        // inline role scheme.  Deriving the grid from the line's own glyph
        // metrics let a single half-width space -- Latin text, therefore
        // measured with the Latin face -- move the whole upper row by the two
        // faces' ascent gap.  The title keeps its glyph-derived box per above.
        const float mainHeight = n3Layout
            ? (ownCharBox
                ? line->n3CharAscent + line->n3CharDescent
                : line->n3DrawHeight)
            : line->staticOverlay
                ? (line->ascent > 0.0f ? line->ascent : -line->bounds.top)
                    + (line->descent > 0.0f ? line->descent : line->bounds.bottom)
                    + visualPad * 2.0f
                : line->legacyLaneHeight;
        const float descent = n3Layout
            ? (ownCharBox ? line->n3CharDescent : line->n3Descent)
            : line->staticOverlay
                ? (line->descent > 0.0f ? line->descent : line->bounds.bottom)
                    + visualPad
                : line->legacyLaneDescent;
        const float ascent = mainHeight - descent;
        const int lanes = style.dualLineLayout ? std::max(style.laneCount, 1) : 1;
        // Ruby allowance is a style-level lane quantity (mirrors Painter's
        // ruby_vertical_extra on the style): every legacy line reserves it,
        // ruby-bearing or not, so baselines don't jump between pages.  N3
        // ignores ruby in the line grid; the title overlay has no ruby and
        // keeps its glyph-derived box.
        const float rubyExtra = n3Layout || line->staticOverlay
            ? 0.0f
            : std::max(
                style.rubyGap + style.rubyFontSize
                    + std::max(style.rubyStrokeWidth, 0.0f),
                0.0f
            );
        const float step = mainHeight + style.lineGap;
        float firstBaseline = static_cast<float>(scene.height) - style.bottomMargin
            - descent - step * static_cast<float>(lanes - 1);
        if (style.verticalPosition == "top") {
            firstBaseline = style.bottomMargin + rubyExtra + ascent;
        } else if (style.verticalPosition == "center") {
            const float totalHeight = mainHeight * static_cast<float>(lanes)
                + style.lineGap * static_cast<float>(lanes - 1);
            firstBaseline = (static_cast<float>(scene.height) - totalHeight) * 0.5f
                + ascent;
            // Painter's shared baseline never consults inline role/guide
            // geometry for lyric lines, so the style-level box plus ruby
            // reserve applies with or without inline styles.  The title keeps
            // centering on the glyphs it actually draws.
            if (lanes == 1 && !n3Layout && line->staticOverlay) {
                firstBaseline = (static_cast<float>(scene.height)
                    - (line->bounds.bottom - line->bounds.top)) * 0.5f
                    - line->bounds.top;
            } else if (lanes == 1 && !n3Layout) {
                const float blockHeight = mainHeight + rubyExtra;
                firstBaseline = (static_cast<float>(scene.height) - blockHeight) * 0.5f
                    + rubyExtra + ascent;
            }
        }
        if (style.verticalPosition == "center") {
            firstBaseline += style.centerOffsetY;
        }
        if (line->resolvedBaselineY.has_value()) {
            firstBaseline = *line->resolvedBaselineY - step * static_cast<float>(line->lane);
        } else if (line->annotationBaselineY.has_value()) {
            firstBaseline = *line->annotationBaselineY - step * static_cast<float>(line->lane);
        }
        float dy = firstBaseline + step * static_cast<float>(line->lane)
            + animation.dy;
        if (style.vertical) {
            const float cellWidth = std::max(
                line->fillBounds.right - line->fillBounds.left, 1.0f
            );
            const float blockHeight = std::max(
                line->fillBounds.bottom - line->fillBounds.top, 1.0f
            );
            const float verticalRubyAllowance = line->verticalRubyAllowance;
            dx = static_cast<float>(scene.width) - style.bottomMargin
                - verticalRubyAllowance - cellWidth * 0.5f
                - static_cast<float>(line->lane)
                    * (cellWidth + verticalRubyAllowance + style.lineGap)
                + animation.dx;
            if (style.verticalPosition == "top") {
                dy = style.bottomMargin;
            } else if (style.verticalPosition == "center") {
                dy = std::max(
                    (static_cast<float>(scene.height) - blockHeight) * 0.5f,
                    0.0f
                );
            } else {
                dy = static_cast<float>(scene.height) - style.bottomMargin
                    - blockHeight;
            }
            dy += animation.dy;
        }
        // Keep authored offsets outside alignment/SmartHorizon and vertical placement.
        dx += style.laneOffsetX;
        signalDx += style.laneOffsetX;
        shapeDx += style.laneOffsetX;
        if (!style.vertical) {
            dy += style.layoutOffsetY + placementOffsetY;
        }
        auto visualVerticalPadding = [](const TextStyle &item, bool ruby) {
            const float stroke = ruby
                ? std::max(item.rubyStrokeWidth, 0.0f)
                    + std::max(item.rubyStroke2Width, 0.0f)
                : std::max(item.strokeWidth, 0.0f)
                    + std::max(item.stroke2Width, 0.0f);
            float top = stroke * 0.5f + 3.0f;
            float bottom = top;
            for (bool after : {false, true}) {
                const std::string decoration = ruby
                    ? item.rubyDecorationKindForState(after)
                    : item.decorationKindForState(after);
                const float glow = ruby
                    ? (after
                        ? item.rubyGlowAfterRadius
                        : item.rubyGlowBeforeRadius)
                    : (after
                        ? item.glowAfterRadius
                        : item.glowBeforeRadius);
                const float shadowY = ruby
                    ? item.rubyShadowOffsetYForState(after)
                    : item.shadowOffsetYForState(after);
                if (decoration == "glow") {
                    top += std::max(glow, 0.0f) * 3.0f;
                    bottom += std::max(glow, 0.0f) * 3.0f;
                } else if (decoration == "shadow") {
                    top += std::max(-shadowY, 0.0f);
                    bottom += std::max(shadowY, 0.0f);
                }
            }
            return std::pair<float, float>{top, bottom};
        };
        auto visualTransformPadding = [](const TextStyle &item, bool ruby) {
            const float stroke = ruby
                ? std::max(item.rubyStrokeWidth, 0.0f)
                    + std::max(item.rubyStroke2Width, 0.0f)
                : std::max(item.strokeWidth, 0.0f)
                    + std::max(item.stroke2Width, 0.0f);
            float padding = stroke * 0.5f + 3.0f;
            for (bool after : {false, true}) {
                const std::string decoration = ruby
                    ? item.rubyDecorationKindForState(after)
                    : item.decorationKindForState(after);
                if (decoration == "glow") {
                    const float glow = ruby
                        ? (after
                            ? item.rubyGlowAfterRadius
                            : item.rubyGlowBeforeRadius)
                        : (after
                            ? item.glowAfterRadius
                            : item.glowBeforeRadius);
                    padding = std::max(
                        padding, stroke * 0.5f + 3.0f + std::max(glow, 0.0f) * 3.0f
                    );
                } else if (decoration == "shadow") {
                    const float shadowX = ruby
                        ? item.rubyShadowOffsetXForState(after)
                        : item.shadowOffsetXForState(after);
                    const float shadowY = ruby
                        ? item.rubyShadowOffsetYForState(after)
                        : item.shadowOffsetYForState(after);
                    padding = std::max(
                        padding,
                        stroke * 0.5f + 3.0f
                            + std::max(std::abs(shadowX), std::abs(shadowY))
                    );
                }
            }
            return padding;
        };
        float contentTop = line->bounds.top;
        float contentBottom = line->bounds.bottom;
        auto [topPad, bottomPad] = visualVerticalPadding(style, false);
        for (const Impl::CachedChar &ch : line->chars) {
            if (ch.styleIndex < 0
                || ch.styleIndex >= static_cast<int>(scene.charStyles.size())) {
                continue;
            }
            const auto padding = visualVerticalPadding(
                scene.charStyles[static_cast<std::size_t>(ch.styleIndex)], false
            );
            topPad = std::max(topPad, padding.first);
            bottomPad = std::max(bottomPad, padding.second);
        }
        // Compact readback bands must follow the complete transformed visual,
        // not the stable line box. N3 avoids this class of clipping by always
        // reading its full-frame target. Preserve our band optimization by
        // transforming a conservatively padded glyph rectangle instead. The
        // horizontal padding is important for CharDrip/SpinFlip: their shear
        // maps glow and shadow pixels from X into a much larger Y extent.
        auto extendAnimatedVisualBounds = [&] (
            ID2D1Geometry *baseGeometry,
            const CharacterAnimationState &animationState,
            float padding
        ) {
            if (baseGeometry == nullptr || !animationState.transformed) {
                return;
            }
            D2D1_RECT_F bounds{};
            checkHr(
                baseGeometry->GetBounds(nullptr, &bounds),
                "ID2D1Geometry::GetBounds(animated readback band)",
                device_
            );
            bounds.left -= padding;
            bounds.top -= padding;
            bounds.right += padding;
            bounds.bottom += padding;
            const D2D1_MATRIX_3X2_F &matrix = animationState.matrix;
            const auto transformedY = [&](float x, float y) {
                return x * matrix._12 + y * matrix._22 + matrix._32;
            };
            const float visualTop = std::min({
                transformedY(bounds.left, bounds.top),
                transformedY(bounds.right, bounds.top),
                transformedY(bounds.left, bounds.bottom),
                transformedY(bounds.right, bounds.bottom),
            });
            const float visualBottom = std::max({
                transformedY(bounds.left, bounds.top),
                transformedY(bounds.right, bounds.top),
                transformedY(bounds.left, bounds.bottom),
                transformedY(bounds.right, bounds.bottom),
            });
            contentTop = std::min(contentTop, visualTop);
            contentBottom = std::max(contentBottom, visualBottom);
        };
        for (std::size_t index = 0; index < line->chars.size(); ++index) {
            const Impl::CachedChar &ch = line->chars[index];
            const TextStyle &charStyle = ch.styleIndex >= 0
                && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                : style;
            extendAnimatedVisualBounds(
                ch.geometry.Get(), characterAnimationAt(index),
                visualTransformPadding(charStyle, false)
            );
        }
        for (const Impl::CachedRuby &ruby : line->rubies) {
            const TextStyle &rubyStyle = ruby.styleIndex >= 0
                && ruby.styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(ruby.styleIndex)]
                : style;
            const float padding = visualTransformPadding(rubyStyle, true);
            for (std::size_t index = 0; index < ruby.chars.size(); ++index) {
                extendAnimatedVisualBounds(
                    ruby.chars[index].geometry.Get(),
                    rubyUnitAnimationAt(ruby, index), padding
                );
            }
        }
        for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
            const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
            contentTop = std::min(contentTop, ruby.bounds.top);
            contentBottom = std::max(contentBottom, ruby.bounds.bottom);
            const TextStyle &rubyStyle = ruby.styleIndex >= 0
                && ruby.styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(ruby.styleIndex)]
                : style;
            const auto padding = visualVerticalPadding(rubyStyle, true);
            topPad = std::max(topPad, padding.first);
            bottomPad = std::max(bottomPad, padding.second);
        }
        // Signal Y anchors follow the style font metrics without the lane's
        // visual pad (and never the N3 box), mirroring the Painter's
        // signal_lit_y which feeds on QFontMetrics of the line style's font.
        const float signalTextMetric =
            (line->laneFontAscent - line->laneFontDescent) * 0.5f;
        const float signalGroupY = style.volumeOffsetY
            - signalGeometry.strokeExtent
            - signalGeometry.size * 0.5f
            - signalTextMetric;
        const float volumeGroupX
            = style.volumeOffsetX - signalGeometry.groupWidth;
        // 柱体几何（供绘制、发光源与合成三处共用）。
        auto volumeBarRectAt = [&](int index) {
            const float left = volumeGroupX + signalGeometry.strokeExtent
                + static_cast<float>(index) * signalGeometry.pitch;
            const float top = signalGroupY + signalGeometry.strokeExtent
                + signalGeometry.alignBaseShift
                + static_cast<float>(index) * signalGeometry.alignDeltaShift;
            const float height = std::max(
                signalGeometry.frontHeight
                    + static_cast<float>(index) * signalGeometry.heightDelta,
                1.0f
            );
            return D2D1::RectF(
                left, top, left + signalGeometry.columnWidth, top + height
            );
        };
        auto volumeBarRoundedRectAt = [&](int index) {
            const D2D1_RECT_F rect = volumeBarRectAt(index);
            const float radius = std::max(
                std::min(
                    rect.right - rect.left, rect.bottom - rect.top
                ) * 0.22f,
                1.0f
            );
            return D2D1::RoundedRect(rect, radius, radius);
        };


        if (signalState.visible) {
            for (int index = 0; index < signalGeometry.count; ++index) {
                const float top = signalGroupY + signalGeometry.strokeExtent
                    + signalGeometry.alignBaseShift
                    + static_cast<float>(index) * signalGeometry.alignDeltaShift;
                const float height = std::max(
                    signalGeometry.frontHeight
                        + static_cast<float>(index) * signalGeometry.heightDelta,
                    1.0f
                );
                contentTop = std::min(
                    contentTop, top - signalGeometry.strokeExtent - 2.0f
                );
                contentBottom = std::max(
                    contentBottom,
                    top + height + signalGeometry.strokeExtent + 2.0f
                );
            }
        }
        const float shapeGroupY = style.litOffsetY - line->laneFontAscent
            - shapeGeometry.size;
        if (shapeState.visible && shapeState.activeIndex >= 0) {
            for (int index = 0; index <= shapeState.activeIndex; ++index) {
                const bool active = index == shapeState.activeIndex;
                const float offsetY = active ? shapeState.dy : 0.0f;
                const float top = shapeGroupY + offsetY;
                const float shadowOffset = style.litShadow
                    ? std::max(shapeGeometry.size * 0.08f, 1.0f)
                    : 0.0f;
                const float left = style.litOffsetX + index
                    * (shapeGeometry.size * 1.5f + shapeGeometry.tracking)
                    + (active ? shapeState.dx : 0.0f);
                const auto entry = lampEntryAt(index, left + shapeGeometry.size * 0.5f,
                    top + shapeGeometry.size * 0.5f);
                const float haloPad = entry.glowRadiusEm * line->style.fontSize;
                const float pad = shapeGeometry.strokeExtent + shadowOffset + haloPad + 2.0f;
                for (float x : {left - pad, left + shapeGeometry.size + pad}) {
                    for (float y : {top - pad, top + shapeGeometry.size + pad}) {
                        const auto point = entry.matrix.TransformPoint(D2D1::Point2F(x, y));
                        contentTop = std::min(contentTop, point.y);
                        contentBottom = std::max(contentBottom, point.y);
                    }
                }
                contentTop = std::min(
                    contentTop,
                    top - shapeGeometry.strokeExtent - 2.0f
                );
                contentBottom = std::max(
                    contentBottom,
                    top + shapeGeometry.size + shadowOffset
                        + shapeGeometry.strokeExtent + 2.0f
                );
            }
        }
        // 装饰粒子会超出文字内容边界（涟漪环/音符上行/拼接飞入的
        // size+travel 量级），回读条带须按最大粒子外扩，否则大尺寸
        // 粒子在行盒上下边缘被裁掉（2026-09 用户实测反馈的 BUG）。
        float burstPadding = 0.0f;
        for (const ParticleBurst &burst : line->bursts) {
            burstPadding = std::max(
                burstPadding,
                burst.sizePx + std::max(burst.travelPx, 0.0f)
            );
        }
        int intervalTop = std::clamp(
            static_cast<int>(std::floor(
                dy + contentTop - topPad - burstPadding
            )),
            0,
            scene.height
        );
        int intervalBottom = std::clamp(
            static_cast<int>(std::ceil(
                dy + contentBottom + bottomPad + burstPadding
            )),
            0,
            scene.height
        );
        if (hasViewportTransform && !line->staticOverlay
            && intervalBottom > intervalTop) {
            auto transformedY = [&](float x, float y) {
                return x * lineViewportTransform._12
                    + y * lineViewportTransform._22
                    + lineViewportTransform._32;
            };
            const float transformedTop = std::min({
                transformedY(0.0f, static_cast<float>(intervalTop)),
                transformedY(static_cast<float>(scene.width), static_cast<float>(intervalTop)),
                transformedY(0.0f, static_cast<float>(intervalBottom)),
                transformedY(static_cast<float>(scene.width), static_cast<float>(intervalBottom)),
            });
            const float transformedBottom = std::max({
                transformedY(0.0f, static_cast<float>(intervalTop)),
                transformedY(static_cast<float>(scene.width), static_cast<float>(intervalTop)),
                transformedY(0.0f, static_cast<float>(intervalBottom)),
                transformedY(static_cast<float>(scene.width), static_cast<float>(intervalBottom)),
            });
            intervalTop = std::clamp(
                static_cast<int>(std::floor(transformedTop)) - 2,
                0,
                scene.height
            );
            intervalBottom = std::clamp(
                static_cast<int>(std::ceil(transformedBottom)) + 2,
                0,
                scene.height
            );
        }
        if (noiseCoverage < 64) {
            intervalBottom = std::min(scene.height, intervalBottom
                + static_cast<int>(std::ceil(style.fontSize * 0.23f)) + 1);
        }
        if (intervalBottom > intervalTop) {
            readbackIntervals.emplace_back(intervalTop, intervalBottom);
        }
        auto imageForPaint = [&](const PaintStyle &paint) -> ID2D1Bitmap1 * {
            const auto found = std::find_if(
                impl_->images.begin(), impl_->images.end(),
                [&](const Impl::CachedImage &image) {
                    return image.path == paint.imagePath
                        && image.modifiedMs == paint.imageModifiedMs
                        && image.size == paint.imageSize;
                }
            );
            return found == impl_->images.end() ? nullptr : found->bitmap.Get();
        };
        auto bitmapImageForGuide = [&](const BitmapGuide &guide, bool after) -> ID2D1Bitmap1 * {
            const std::wstring &path = after && !guide.afterPath.empty()
                ? guide.afterPath
                : guide.beforePath;
            const std::uint64_t modifiedMs = after && !guide.afterPath.empty()
                ? guide.afterModifiedMs
                : guide.beforeModifiedMs;
            const std::uint64_t size = after && !guide.afterPath.empty()
                ? guide.afterSize
                : guide.beforeSize;
            const auto found = std::find_if(
                impl_->images.begin(), impl_->images.end(),
                [&](const Impl::CachedImage &image) {
                    return image.path == path
                        && image.modifiedMs == modifiedMs
                        && image.size == size;
                }
            );
            if (found == impl_->images.end()) {
                return nullptr;
            }
            // 动图（GIF）按渲染时间选帧：与 Python 侧
            // metrics.AnimatedGuideImage.frame_at 同一契约（循环取模 +
            // 累积延时表线性查找），锚点来自 IR 的 anim_anchor_ms。
            if (found->frames.size() > 1 && found->frames.size() == found->frameDelaysMs.size()) {
                int totalMs = 0;
                for (int delay : found->frameDelaysMs) {
                    totalMs += delay;
                }
                if (totalMs > 0) {
                    const long long elapsed = std::max(
                        static_cast<long long>(tMs) - static_cast<long long>(guide.animAnchorMs),
                        0LL
                    );
                    const long long position = elapsed % totalMs;
                    long long cumulative = 0;
                    for (std::size_t index = 0; index < found->frameDelaysMs.size(); ++index) {
                        cumulative += found->frameDelaysMs[index];
                        if (position < cumulative) {
                            return found->frames[index].Get();
                        }
                    }
                }
                return found->frames.back().Get();
            }
            return found->bitmap.Get();
        };
        const auto roleMainFillBounds = [&](int styleIndex) {
            const auto found = line->horizontalFillBoundsByStyle.find(styleIndex);
            if (found != line->horizontalFillBoundsByStyle.end()) {
                return found->second;
            }
            D2D1_RECT_F bounds = line->fillBounds;
            if (line->bounds.right > line->bounds.left) {
                bounds.left = line->bounds.left;
                bounds.right = line->bounds.right;
            }
            return bounds;
        };
        // 「真一组」柱体横向渐变跨度：柱组外接框 ∪ 行内最左角色样式
        // （= 第一角色）的横向跨度。auto 档正文侧已由 configure 把该样式
        // 跨度左缘拓宽到柱左缘（同一左缘，两端一条渐变带）；role 档正文
        // 渐变不动、柱体单独取并集跨度。仅横向渐变消费（镜像 Painter 的
        // fill_band_rect / fill_brush_rect 口径）。
        const auto volumeBandRect = [&](const D2D1_RECT_F &barGroupRect) {
            D2D1_RECT_F band = barGroupRect;
            const auto firstStyle = std::min_element(
                line->horizontalFillBoundsByStyle.begin(),
                line->horizontalFillBoundsByStyle.end(),
                [](
                    const std::pair<const int, D2D1_RECT_F> &left,
                    const std::pair<const int, D2D1_RECT_F> &right
                ) {
                    return left.second.left < right.second.left;
                }
            );
            if (firstStyle != line->horizontalFillBoundsByStyle.end()) {
                band.left = std::min(band.left, firstStyle->second.left);
                band.right = std::max(band.right, firstStyle->second.right);
            }
            return band;
        };
        const auto barBrushRect = [&](
            const PaintStyle &paint, const D2D1_RECT_F &groupRect
        ) {
            return paint.mode == "gradient_horizontal"
                ? volumeBandRect(groupRect)
                : groupRect;
        };
        // Image-fill brushes tile in logical canvas units (Painter parity):
        // physical layout already carries this factor, so the bitmap scale
        // must multiply it in or the sampled image region would drift with
        // the preview render-target dpr (small vs large preview windows).
        const float layoutScale = std::max(scene.layoutReferenceScale, 0.01f);
        auto paintBrushAt = [&](const PaintStyle &paint, const D2D1_RECT_F &rect,
                                 const RgbaColor &fallback,
                                 float offsetX, float offsetY) {
            D2D1_RECT_F effectiveRect = rect;
            ID2D1Bitmap1 *image = imageForPaint(paint);
            const float canvasDx = dx + offsetX;
            const float canvasDy = dy + offsetY;
            const bool gradientPositionDependent = paint.mode == "gradient_horizontal"
                || paint.mode == "gradient_vertical"
                || paint.mode == "split_vertical";
            const auto samePosition = [&](const Impl::CachedBrush &entry) {
                if (gradientPositionDependent) {
                    return entry.rect.left == effectiveRect.left
                        && entry.rect.top == effectiveRect.top
                        && entry.rect.right == effectiveRect.right
                        && entry.rect.bottom == effectiveRect.bottom;
                }
                if (paint.mode == "image") {
                    return entry.canvasDx == canvasDx
                        && entry.canvasDy == canvasDy;
                }
                return true;
            };
            Microsoft::WRL::ComPtr<ID2D1Brush> brush;
            if (impl_->resourceCacheEnabled) {
                const auto found = std::find_if(
                    impl_->brushes.begin(), impl_->brushes.end(),
                    [&](const Impl::CachedBrush &entry) {
                        return entry.paint == paint
                            && entry.fallback == fallback
                            && entry.imageIdentity == image
                            && samePosition(entry);
                    }
                );
                if (found != impl_->brushes.end()) {
                    found->lastUse = ++impl_->brushUseSerial;
                    brush = found->brush;
                    if (impl_->countersEnabled) {
                        ++impl_->diagnostics.brushCacheHits;
                    }
                } else {
                    if (impl_->countersEnabled) {
                        ++impl_->diagnostics.brushCacheMisses;
                    }
                    brush = createPaintBrush(
                        context, paint, effectiveRect, fallback, device_, image,
                        canvasDx, canvasDy,
                        impl_->countersEnabled
                            ? &frameDiagnostics.brushCreated
                            : nullptr,
                        layoutScale
                    );
                    if (impl_->brushes.size() >= Impl::brushCapacity) {
                        const auto oldest = std::min_element(
                            impl_->brushes.begin(), impl_->brushes.end(),
                            [](const Impl::CachedBrush &left,
                               const Impl::CachedBrush &right) {
                                return left.lastUse < right.lastUse;
                            }
                        );
                        impl_->brushes.erase(oldest);
                        if (impl_->countersEnabled) {
                            ++impl_->diagnostics.brushCacheEvictions;
                        }
                    }
                    impl_->brushes.push_back(Impl::CachedBrush{
                        paint,
                        fallback,
                        image,
                        effectiveRect,
                        canvasDx,
                        canvasDy,
                        brush,
                        ++impl_->brushUseSerial,
                    });
                }
            } else {
                brush = createPaintBrush(
                    context, paint, effectiveRect, fallback, device_, image,
                    canvasDx, canvasDy,
                    impl_->countersEnabled
                        ? &frameDiagnostics.brushCreated
                        : nullptr,
                    layoutScale
                );
            }
            if (brush) {
                updatePaintBrush(
                    brush.Get(), paint, effectiveRect, canvasDx, canvasDy,
                    layoutScale
                );
                brush->SetOpacity(globalOpacity);
            }
            return brush;
        };
        auto paintBrush = [&](const PaintStyle &paint, const D2D1_RECT_F &rect,
                              const RgbaColor &fallback) {
            return paintBrushAt(paint, rect, fallback, 0.0f, 0.0f);
        };
        const auto mainPaintBounds = [&](const PaintStyle &paint, int styleIndex) {
            return paint.mode == "gradient_horizontal"
                ? roleMainFillBounds(styleIndex)
                : line->fillBounds;
        };
        Microsoft::WRL::ComPtr<ID2D1Brush> beforeFill = paintBrush(
            style.beforeFillPaint, mainPaintBounds(style.beforeFillPaint, -1), style.beforeFill
        );
        Microsoft::WRL::ComPtr<ID2D1Brush> afterFill = paintBrush(
            style.afterFillPaint, mainPaintBounds(style.afterFillPaint, -1), style.afterFill
        );
        Microsoft::WRL::ComPtr<ID2D1Brush> beforeStroke = paintBrush(
            style.beforeStrokePaint, mainPaintBounds(style.beforeStrokePaint, -1), style.beforeStroke
        );
        Microsoft::WRL::ComPtr<ID2D1Brush> afterStroke = paintBrush(
            style.afterStrokePaint, mainPaintBounds(style.afterStrokePaint, -1), style.afterStroke
        );
        Microsoft::WRL::ComPtr<ID2D1Brush> beforeStroke2 = paintBrush(
            style.beforeStroke2Paint, mainPaintBounds(style.beforeStroke2Paint, -1), style.beforeStroke2
        );
        Microsoft::WRL::ComPtr<ID2D1Brush> afterStroke2 = paintBrush(
            style.afterStroke2Paint, mainPaintBounds(style.afterStroke2Paint, -1), style.afterStroke2
        );
        Microsoft::WRL::ComPtr<ID2D1Brush> beforeDecor = paintBrush(
            style.beforeDecorPaint, mainPaintBounds(style.beforeDecorPaint, -1), style.beforeDecor
        );
        Microsoft::WRL::ComPtr<ID2D1Brush> afterDecor = paintBrush(
            style.afterDecorPaint, mainPaintBounds(style.afterDecorPaint, -1), style.afterDecor
        );

        const bool reverseVertical = style.vertical && line->wipeReverse;
        const bool rtl = !style.vertical
            && (style.rightToLeft != line->wipeReverse);
        const bool noWipe = line->karaokeAnimation == "no_wipe";
        const auto wipePositionAt = [&](const Impl::CachedChar &ch) {
            if (ch.wipePoints.empty()) {
                if (noWipe) {
                    return tMs >= ch.endMs ? 1.0f : 0.0f;
                }
                const int duration = std::max(ch.endMs - ch.startMs, 1);
                return std::clamp(
                    static_cast<float>(tMs - ch.startMs) / static_cast<float>(duration),
                    0.0f, 1.0f
                );
            }
            if (noWipe) {
                return tMs >= ch.wipePoints.back().timeMs
                    ? ch.wipePoints.back().position
                    : ch.wipePoints.front().position;
            }
            return effects::wipePositionAt(ch.wipePoints, tMs);
        };
        const auto wipeCoordinateAt = [&](const Impl::CachedChar &ch) {
            const float position = wipePositionAt(ch);
            return style.vertical
                ? (reverseVertical
                    ? ch.bottom - (ch.bottom - ch.top) * position
                    : ch.top + (ch.bottom - ch.top) * position)
                : (rtl
                    ? ch.right - (ch.right - ch.left) * position
                     : ch.left + (ch.right - ch.left) * position);
        };
        const auto unclampedWipePositionAt = [&](const Impl::CachedChar &ch) {
            if (noWipe) {
                if (ch.wipePoints.empty()) {
                    return tMs >= ch.endMs ? 1.0f : 0.0f;
                }
                return tMs >= ch.wipePoints.back().timeMs
                    ? ch.wipePoints.back().position
                    : ch.wipePoints.front().position;
            }
            if (ch.wipePoints.size() < 2) {
                const int duration = std::max(ch.endMs - ch.startMs, 1);
                return static_cast<float>(tMs - ch.startMs)
                    / static_cast<float>(duration);
            }
            if (tMs < ch.wipePoints.front().timeMs) {
                return ch.wipePoints.front().position;
            }
            std::size_t begin = 0;
            for (std::size_t index = ch.wipePoints.size() - 1; index > 0; --index) {
                if (ch.wipePoints[index - 1].timeMs <= tMs) {
                    begin = index - 1;
                    break;
                }
            }
            const WipePoint &previous = ch.wipePoints[begin];
            const WipePoint &following = ch.wipePoints[begin + 1];
            const int duration = following.timeMs - previous.timeMs;
            if (duration == 0) {
                return following.position;
            }
            return previous.position
                + (following.position - previous.position)
                    * static_cast<float>(tMs - previous.timeMs)
                    / static_cast<float>(duration);
        };
        const auto unclampedWipeCoordinateAt = [&](const Impl::CachedChar &ch) {
            const float position = unclampedWipePositionAt(ch);
            return style.vertical
                ? (reverseVertical
                    ? ch.bottom - (ch.bottom - ch.top) * position
                    : ch.top + (ch.bottom - ch.top) * position)
                : (rtl
                    ? ch.right - (ch.right - ch.left) * position
                    : ch.left + (ch.right - ch.left) * position);
        };
        enum class N3WipePhase { Before, After, Wiping };
        const auto wipePhaseAt = [&](const std::vector<Impl::CachedChar> &chars,
                                     std::size_t index) {
            const Impl::CachedChar &ch = chars[index];
            const int start = wipeStartMs(ch);
            const int end = wipeEndMs(ch);
            bool wiping = start < tMs && tMs < end && start != end;
            if (!wiping && index + 1 < chars.size()) {
                const int followingEnd = wipeEndMs(chars[index + 1]);
                wiping = start < tMs && tMs < followingEnd
                    && start != followingEnd;
            }
            if (wiping) {
                return N3WipePhase::Wiping;
            }
            return tMs <= start ? N3WipePhase::Before : N3WipePhase::After;
        };
        const auto delegatedWipeCoordinateAt = [&](
            const std::vector<Impl::CachedChar> &chars, std::size_t index
        ) {
            const Impl::CachedChar &ch = chars[index];
            if (tMs > wipeEndMs(ch) && index + 1 < chars.size()
                && chars[index + 1].geometry != nullptr) {
                return wipeCoordinateAt(chars[index + 1]);
            }
            return tMs > wipeEndMs(ch)
                ? unclampedWipeCoordinateAt(ch)
                : wipeCoordinateAt(ch);
        };
        const auto charWipeComplete = [&](std::size_t charIndex) {
            return charIndex < line->chars.size()
                && wipePhaseAt(line->chars, charIndex) == N3WipePhase::After;
        };
        float wipeEdge = style.vertical
            ? (reverseVertical ? line->fillBounds.bottom : line->fillBounds.top)
            : (rtl ? line->bounds.right : line->bounds.left);
        for (std::size_t charIndex = 0; charIndex < line->chars.size(); ++charIndex) {
            const Impl::CachedChar &ch = line->chars[charIndex];
            if (tMs < wipeStartMs(ch)) {
                if (charIndex > 0) {
                    // A finished character rests inside the timing gap while
                    // the line is still clipped. Resting the front at that
                    // character's own endpoint (ink + primary edge / 2) cuts
                    // its outer stroke2 ring, but resting it on the following
                    // character's start front is too far: the legacy after
                    // stack draws EVERY character through one clip rect, and
                    // the next character's stroke2 ring reaches s2/2 past its
                    // wipe-left, so its left sliver would paint in after
                    // colours. Rest between the two painted extents instead:
                    // pull back by the decoration overhang, and never cover
                    // less than the pre-fix resting edge.
                    const TextStyle &charStyle = ch.styleIndex >= 0
                        && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                        ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                        : style;
                    const float decor = std::max(charStyle.stroke2Width, 0.0f) * 0.5f
                        + 0.5f;
                    const float resting = wipeCoordinateAt(ch)
                        + ((style.vertical ? reverseVertical : rtl) ? decor : -decor);
                    wipeEdge = (style.vertical ? !reverseVertical : !rtl)
                        ? std::max(wipeEdge, resting)
                        : std::min(wipeEdge, resting);
                }
                break;
            }
            wipeEdge = wipeCoordinateAt(ch);
            // At the exact hand-off frame N3 still uses this character's
            // AdjustWipeEnd endpoint. The following scanline takes over on
            // the next sample.
            if (tMs <= wipeEndMs(ch)) {
                break;
            }
        }
        // Painter releases the wipe once every timing segment is complete.
        // Keeping the final clip would leave before-colour pixels in outer
        // antialiasing, stroke2, shadow and glow extents.
        const bool mainWipeComplete = !line->chars.empty()
            && std::all_of(
                line->chars.begin(), line->chars.end(),
                [&](const Impl::CachedChar &ch) { return tMs >= wipeEndMs(ch); }
            );
        using UtopiaWipe = std::pair<D2D1_RECT_F, float>;
        std::vector<UtopiaWipe> utopiaCharWipeCache(line->chars.size());
        std::vector<bool> utopiaCharWipeReady(line->chars.size(), false);
        auto utopiaCharWipe = [&](std::size_t charIndex) {
            D2D1_RECT_F bounds{};
            if (charIndex >= line->chars.size()) {
                return UtopiaWipe{bounds, 0.0f};
            }
            if (utopiaCharWipeReady[charIndex]) {
                return utopiaCharWipeCache[charIndex];
            }
            std::size_t wipeIndex = charIndex;
            if (charIndex < line->chars.size()
                && tMs > wipeEndMs(line->chars[charIndex])
                && charIndex + 1 < line->chars.size()
                && line->chars[charIndex + 1].geometry != nullptr) {
                wipeIndex = charIndex + 1;
            }
            ID2D1Geometry *geometry = charGeometryAt(charIndex);
            if (geometry == nullptr) {
                utopiaCharWipeReady[charIndex] = true;
                utopiaCharWipeCache[charIndex] = UtopiaWipe{bounds, 0.0f};
                return utopiaCharWipeCache[charIndex];
            }
            checkHr(
                geometry->GetBounds(nullptr, &bounds),
                "ID2D1Geometry::GetBounds(utopia wipe)",
                device_
            );
            // The wipe edge delegates to the following character while that
            // character is still wiping, but the clip rect must keep covering
            // this character's own glyph; only the edge travels across the
            // delegated extent.
            D2D1_RECT_F wipeBounds = bounds;
            if (wipeIndex != charIndex) {
                ID2D1Geometry *wipeGeometry = charGeometryAt(wipeIndex);
                if (wipeGeometry == nullptr) {
                    wipeIndex = charIndex;
                } else {
                    checkHr(
                        wipeGeometry->GetBounds(nullptr, &wipeBounds),
                        "ID2D1Geometry::GetBounds(utopia wipe)",
                        device_
                    );
                }
            }
            const Impl::CachedChar &ch = line->chars[wipeIndex];
            const TextStyle &charStyle = ch.styleIndex >= 0
                && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                : style;
            const float edgeHalf = static_cast<float>(
                std::max(static_cast<int>(charStyle.strokeWidth), 0) / 2
            );
            const float left = std::floor(wipeBounds.left) - edgeHalf;
            const float right = std::ceil(wipeBounds.right) + edgeHalf;
            float ratio = 0.0f;
            const CharacterAnimationState animationState = characterAnimationAt(wipeIndex);
            if (animationState.utopiaExit) {
                ratio = 1.0f;
            } else if (tMs > wipeStartMs(ch)) {
                ratio = tMs > wipeEndMs(ch)
                    ? unclampedWipePositionAt(ch)
                    : wipePositionAt(ch);
            }
            utopiaCharWipeReady[charIndex] = true;
            utopiaCharWipeCache[charIndex] = UtopiaWipe{
                bounds,
                style.vertical
                    ? (reverseVertical
                        ? std::ceil(wipeBounds.bottom) + edgeHalf
                            - std::max(
                                std::ceil(wipeBounds.bottom)
                                    - std::floor(wipeBounds.top) + edgeHalf * 2.0f,
                                1.0f
                            ) * ratio
                        : std::floor(wipeBounds.top) - edgeHalf
                            + std::max(
                                std::ceil(wipeBounds.bottom)
                                    - std::floor(wipeBounds.top) + edgeHalf * 2.0f,
                                1.0f
                            ) * ratio)
                    : (rtl
                        ? right - std::max(right - left, 1.0f) * ratio
                        : left + std::max(right - left, 1.0f) * ratio)
            };
            return utopiaCharWipeCache[charIndex];
        };
        std::vector<std::vector<UtopiaWipe>> utopiaRubyWipeCache;
        std::vector<std::vector<bool>> utopiaRubyWipeReady;
        utopiaRubyWipeCache.reserve(line->rubies.size());
        utopiaRubyWipeReady.reserve(line->rubies.size());
        for (const Impl::CachedRuby &ruby : line->rubies) {
            utopiaRubyWipeCache.emplace_back(ruby.chars.size());
            utopiaRubyWipeReady.emplace_back(ruby.chars.size(), false);
        }
        auto utopiaRubyUnitWipe = [&](const Impl::CachedRuby &ruby,
                                      std::size_t rubyIndex,
                                      std::size_t unitIndex,
                                      const TextStyle &rubyStyle) {
            D2D1_RECT_F bounds{};
            if (rubyIndex >= utopiaRubyWipeCache.size()
                || unitIndex >= utopiaRubyWipeCache[rubyIndex].size()) {
                return UtopiaWipe{bounds, 0.0f};
            }
            if (utopiaRubyWipeReady[rubyIndex][unitIndex]) {
                return utopiaRubyWipeCache[rubyIndex][unitIndex];
            }
            ID2D1Geometry *geometry = rubyGeometryAt(rubyIndex, unitIndex);
            if (geometry == nullptr || unitIndex >= ruby.chars.size()) {
                utopiaRubyWipeReady[rubyIndex][unitIndex] = true;
                utopiaRubyWipeCache[rubyIndex][unitIndex] = UtopiaWipe{bounds, 0.0f};
                return utopiaRubyWipeCache[rubyIndex][unitIndex];
            }
            checkHr(
                geometry->GetBounds(nullptr, &bounds),
                "ID2D1Geometry::GetBounds(utopia ruby wipe)",
                device_
            );
            const Impl::CachedChar &unit = ruby.chars[unitIndex];
            const float edgeHalf = static_cast<float>(
                std::max(static_cast<int>(rubyStyle.rubyStrokeWidth), 0) / 2
            );
            const float left = std::floor(bounds.left) - edgeHalf;
            const float right = std::ceil(bounds.right) + edgeHalf;
            float ratio = 0.0f;
            const CharacterAnimationState animationState = rubyUnitAnimationAt(
                ruby, unitIndex
            );
            if (animationState.utopiaExit || tMs >= wipeEndMs(unit)) {
                ratio = 1.0f;
            } else if (tMs > wipeStartMs(unit)) {
                ratio = wipePositionAt(unit);
            }
            utopiaRubyWipeReady[rubyIndex][unitIndex] = true;
            utopiaRubyWipeCache[rubyIndex][unitIndex] = UtopiaWipe{
                bounds,
                style.vertical
                    ? (reverseVertical
                        ? std::ceil(bounds.bottom) + edgeHalf
                            - std::max(
                                std::ceil(bounds.bottom) - std::floor(bounds.top)
                                    + edgeHalf * 2.0f,
                                1.0f
                            ) * ratio
                        : std::floor(bounds.top) - edgeHalf
                            + std::max(
                                std::ceil(bounds.bottom) - std::floor(bounds.top)
                                    + edgeHalf * 2.0f,
                                1.0f
                            ) * ratio)
                    : (rtl
                        ? right - std::max(right - left, 1.0f) * ratio
                        : left + std::max(right - left, 1.0f) * ratio)
            };
            return utopiaRubyWipeCache[rubyIndex][unitIndex];
        };

        const float geometryPad = std::max(style.strokeWidth + style.stroke2Width, 2.0f) + 4.0f;
        // N3 splits before/after colours with a full-frame vertical clip
        // (0..MovieInfo.Height). A line-local vertical clip creates a hard
        // horizontal seam when Utopia/CharDrip moves a glyph outside the
        // stable row. Keep a deliberately oversized local range so the target
        // surface, not the row box, is the only vertical boundary.
        const float fullWipeClipTop = -static_cast<float>(scene.height) * 2.0f;
        const float fullWipeClipBottom = static_cast<float>(scene.height) * 2.0f;
        const auto directionalWipeClip = [&](const D2D1_RECT_F &bounds,
                                             float edge, float pad, bool after) {
            if (style.vertical) {
                if (reverseVertical) {
                    return after
                        ? D2D1::RectF(
                            bounds.left - pad, edge,
                            bounds.right + pad, bounds.bottom + pad
                        )
                        : D2D1::RectF(
                            bounds.left - pad, bounds.top - pad,
                            bounds.right + pad, edge
                        );
                }
                return after
                    ? D2D1::RectF(
                        bounds.left - pad, bounds.top - pad,
                        bounds.right + pad, edge
                    )
                    : D2D1::RectF(
                        bounds.left - pad, edge,
                        bounds.right + pad, bounds.bottom + pad
                    );
            }
            if (rtl) {
                return after
                    ? D2D1::RectF(
                        edge, fullWipeClipTop,
                        bounds.right + pad, fullWipeClipBottom
                    )
                    : D2D1::RectF(
                        bounds.left - pad, fullWipeClipTop,
                        edge, fullWipeClipBottom
                    );
            }
            return after
                ? D2D1::RectF(
                    bounds.left - pad, fullWipeClipTop,
                    edge, fullWipeClipBottom
                )
                : D2D1::RectF(
                    edge, fullWipeClipTop,
                    bounds.right + pad, fullWipeClipBottom
                );
        };
        const D2D1_RECT_F afterClip = style.vertical
            ? (reverseVertical
                ? D2D1::RectF(
                    line->bounds.left - geometryPad,
                    wipeEdge,
                    line->bounds.right + geometryPad,
                    line->fillBounds.bottom + geometryPad
                )
                : D2D1::RectF(
                    line->bounds.left - geometryPad,
                    line->fillBounds.top - geometryPad,
                    line->bounds.right + geometryPad,
                    wipeEdge
                ))
            : (rtl
                ? D2D1::RectF(
                    wipeEdge,
                    fullWipeClipTop,
                    line->bounds.right + geometryPad,
                    fullWipeClipBottom
                )
                : D2D1::RectF(
                    line->bounds.left - geometryPad,
                    fullWipeClipTop,
                    wipeEdge,
                    fullWipeClipBottom
                ));
        const bool hasAfterWipe = style.vertical
            ? (reverseVertical
                ? wipeEdge < line->fillBounds.bottom
                : wipeEdge > line->fillBounds.top)
            : (rtl ? wipeEdge < line->bounds.right : wipeEdge > line->bounds.left);
        auto bitmapGuideNoWipe = [&](const Impl::CachedChar &ch) {
            return ch.bitmapGuide.has_value() && ch.bitmapGuide->afterPath.empty();
        };
        // N3 文字装饰（shadow / glow）套用到位图导唱符：ColorMatrix 把图片
        // Alpha 染成飾り色（走字前后两态，仅有走字后图片时切到后态），
        // shadow 按偏移平移绘制、glow 级联 GaussianBlur（BlurLevel+1 层，
        // 与文字发光同一 sigma 公式）。效果直接画到帧目标上，继承调用方已
        // 设置的 wipe 分侧裁切；NoDecor 跳过（@Emoji NoDecor 语义）。
        auto acquireDecorEffect = [&](
            const IID &effectId,
            std::vector<Microsoft::WRL::ComPtr<ID2D1Effect>> &pool,
            std::size_t &inUse,
            const char *operation
        ) -> ID2D1Effect * {
            if (inUse < pool.size()) {
                return pool[inUse++].Get();
            }
            Microsoft::WRL::ComPtr<ID2D1Effect> effect;
            checkHr(
                context->CreateEffect(
                    effectId, effect.ReleaseAndGetAddressOf()
                ),
                operation,
                device_
            );
            pool.push_back(effect);
            ++inUse;
            return pool.back().Get();
        };
        // 渐变飾り（gradient_horizontal / gradient_vertical / split_vertical）
        // 按画刷语义在 CPU 上采样成位图：native 像素 (x,y) 对应位图导唱符矩形
        // 内的设备坐标，t 沿整行 fillBounds 量取，与 createPaintBrush 的
        // 线性渐变映射同口径（GAMMA_2_2 = 分量直插，split 为硬边界）。
        auto decorGradientBitmap = [&](
            const PaintStyle &paint,
            const D2D1_RECT_F &fillBounds,
            const D2D1_RECT_F &bitmapRect,
            float pixelW,
            float pixelH
        ) -> ID2D1Bitmap1 * {
            const bool gradient = paint.mode == "gradient_horizontal"
                || paint.mode == "gradient_vertical"
                || paint.mode == "split_vertical";
            if (!gradient || paint.stops.empty()) {
                return nullptr;
            }
            const std::uint32_t width = std::max<std::uint32_t>(
                static_cast<std::uint32_t>(std::lround(pixelW)), 1
            );
            const std::uint32_t height = std::max<std::uint32_t>(
                static_cast<std::uint32_t>(std::lround(pixelH)), 1
            );
            const auto sameRect = [](const D2D1_RECT_F &left,
                                     const D2D1_RECT_F &right) {
                return std::abs(left.left - right.left) < 0.5f
                    && std::abs(left.top - right.top) < 0.5f
                    && std::abs(left.right - right.right) < 0.5f
                    && std::abs(left.bottom - right.bottom) < 0.5f;
            };
            for (Impl::CachedDecorGradient &entry : impl_->decorGradientCache) {
                if (entry.paint == paint
                    && entry.width == width
                    && entry.height == height
                    && sameRect(entry.fillBounds, fillBounds)
                    && sameRect(entry.bitmapRect, bitmapRect)) {
                    entry.lastUse = ++impl_->decorGradientUseSerial;
                    return entry.bitmap.Get();
                }
            }
            std::vector<PaintStop> ordered = paint.stops;
            std::stable_sort(
                ordered.begin(), ordered.end(),
                [](const PaintStop &left, const PaintStop &right) {
                    return left.position < right.position;
                }
            );
            if (ordered.size() == 1) {
                ordered.push_back(PaintStop{1.0f, ordered.front().color});
            }
            const bool split = paint.mode == "split_vertical";
            const auto sampleAt = [&](float t) -> RgbaColor {
                if (split) {
                    if (t <= ordered.front().position) {
                        return ordered.front().color;
                    }
                    for (std::size_t index = 1; index < ordered.size(); ++index) {
                        if (t <= ordered[index].position) {
                            return ordered[index - 1].color;
                        }
                    }
                    return ordered.back().color;
                }
                t = std::clamp(t, 0.0f, 1.0f);
                if (t <= ordered.front().position) {
                    return ordered.front().color;
                }
                for (std::size_t index = 1; index < ordered.size(); ++index) {
                    if (t <= ordered[index].position) {
                        const PaintStop &lo = ordered[index - 1];
                        const PaintStop &hi = ordered[index];
                        const float span = std::max(
                            hi.position - lo.position, 1e-6f
                        );
                        const float factor = std::clamp(
                            (t - lo.position) / span, 0.0f, 1.0f
                        );
                        const auto mix = [&](std::uint8_t a, std::uint8_t b) {
                            return static_cast<std::uint8_t>(
                                std::lround(a + (b - a) * factor)
                            );
                        };
                        return RgbaColor{
                            mix(lo.color.red, hi.color.red),
                            mix(lo.color.green, hi.color.green),
                            mix(lo.color.blue, hi.color.blue),
                            mix(lo.color.alpha, hi.color.alpha),
                        };
                    }
                }
                return ordered.back().color;
            };
            const float scaleX = (bitmapRect.right - bitmapRect.left) / pixelW;
            const float scaleY = (bitmapRect.bottom - bitmapRect.top) / pixelH;
            const float fillW = std::max(
                fillBounds.right - fillBounds.left, 1.0f
            );
            const float fillH = std::max(
                fillBounds.bottom - fillBounds.top, 1.0f
            );
            const bool horizontal = paint.mode == "gradient_horizontal";
            std::vector<std::uint8_t> pixels(
                static_cast<std::size_t>(width) * height * 4, 0
            );
            for (std::uint32_t y = 0; y < height; ++y) {
                for (std::uint32_t x = 0; x < width; ++x) {
                    const float deviceX = bitmapRect.left + (x + 0.5f) * scaleX;
                    const float deviceY = bitmapRect.top + (y + 0.5f) * scaleY;
                    const float t = horizontal
                        ? (deviceX - fillBounds.left) / fillW
                        : (deviceY - fillBounds.top) / fillH;
                    const RgbaColor color = sampleAt(t);
                    const float alpha = color.alpha / 255.0f;
                    std::uint8_t *pixel = &pixels[
                        (static_cast<std::size_t>(y) * width + x) * 4
                    ];
                    pixel[0] = static_cast<std::uint8_t>(
                        std::lround(color.blue * alpha)
                    );
                    pixel[1] = static_cast<std::uint8_t>(
                        std::lround(color.green * alpha)
                    );
                    pixel[2] = static_cast<std::uint8_t>(
                        std::lround(color.red * alpha)
                    );
                    pixel[3] = color.alpha;
                }
            }
            const D2D1_BITMAP_PROPERTIES1 properties = D2D1::BitmapProperties1(
                D2D1_BITMAP_OPTIONS_NONE,
                D2D1::PixelFormat(
                    DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED
                )
            );
            Impl::CachedDecorGradient entry;
            entry.paint = paint;
            entry.fillBounds = fillBounds;
            entry.bitmapRect = bitmapRect;
            entry.width = width;
            entry.height = height;
            checkHr(
                context->CreateBitmap(
                    D2D1::SizeU(width, height),
                    pixels.data(),
                    width * 4,
                    properties,
                    entry.bitmap.ReleaseAndGetAddressOf()
                ),
                "ID2D1DeviceContext::CreateBitmap(bitmap guide decor gradient)",
                device_
            );
            entry.lastUse = ++impl_->decorGradientUseSerial;
            constexpr std::size_t kDecorGradientCap = 8;
            if (impl_->decorGradientCache.size() >= kDecorGradientCap) {
                const auto oldest = std::min_element(
                    impl_->decorGradientCache.begin(),
                    impl_->decorGradientCache.end(),
                    [](const Impl::CachedDecorGradient &left,
                       const Impl::CachedDecorGradient &right) {
                        return left.lastUse < right.lastUse;
                    }
                );
                impl_->decorGradientCache.erase(oldest);
            }
            impl_->decorGradientCache.push_back(std::move(entry));
            return impl_->decorGradientCache.back().bitmap.Get();
        };
        auto drawBitmapGuideDecor = [&](
            const Impl::CachedChar &ch,
            ID2D1Bitmap1 *bitmap,
            bool after,
            float opacity
        ) {
            const BitmapGuide &guide = *ch.bitmapGuide;
            if (guide.noDecor || opacity <= 0.0f) {
                return;
            }
            const TextStyle &charStyle = ch.styleIndex >= 0
                && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                : style;
            const bool wiped = after && !guide.afterPath.empty();
            const std::string decorationKind =
                charStyle.decorationKindForState(wiped);
            const bool isGlow = decorationKind == "glow";
            const float guideShadowOffsetX =
                charStyle.shadowOffsetXForState(wiped);
            const float guideShadowOffsetY =
                charStyle.shadowOffsetYForState(wiped);
            const bool isShadow = decorationKind == "shadow"
                && (guideShadowOffsetX != 0.0f
                    || guideShadowOffsetY != 0.0f);
            if (!isGlow && !isShadow) {
                return;
            }
            const PaintStyle &paint = wiped
                ? charStyle.afterDecorPaint
                : charStyle.beforeDecorPaint;
            const RgbaColor &decor = wiped
                ? charStyle.afterDecor
                : charStyle.beforeDecor;
            const D2D1_SIZE_U pixelSize = bitmap->GetPixelSize();
            const float pixelW = std::max(
                static_cast<float>(pixelSize.width), 1.0f
            );
            const float pixelH = std::max(
                static_cast<float>(pixelSize.height), 1.0f
            );
            const float rectW = ch.bitmapRect.right - ch.bitmapRect.left;
            const float rectH = ch.bitmapRect.bottom - ch.bitmapRect.top;
            if (rectW <= 0.0f || rectH <= 0.0f) {
                return;
            }
            // shadow 装饰用 FillOpacityMask + 完整画刷：纯色 / 渐变 /
            // 千层 / 贴图统一支持，剪影平移到偏移位置（src→dest 隐含缩放）。
            if (isShadow) {
                Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrush(
                    paint, mainPaintBounds(paint, ch.styleIndex), decor
                );
                if (!brush) {
                    return;
                }
                brush->SetOpacity(opacity);
                const D2D1_RECT_F shadowDest = D2D1::RectF(
                    ch.bitmapRect.left + guideShadowOffsetX,
                    ch.bitmapRect.top + guideShadowOffsetY,
                    ch.bitmapRect.right + guideShadowOffsetX,
                    ch.bitmapRect.bottom + guideShadowOffsetY
                );
                const D2D1_RECT_F sourceRect = D2D1::RectF(
                    0.0f, 0.0f, pixelW, pixelH
                );
                context->SetAntialiasMode(D2D1_ANTIALIAS_MODE_ALIASED);
                context->FillOpacityMask(
                    bitmap,
                    brush.Get(),
                    D2D1_OPACITY_MASK_CONTENT_GRAPHICS,
                    &shadowDest,
                    &sourceRect
                );
                context->SetAntialiasMode(D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
                return;
            }
            const float requestedRadius = wiped
                ? charStyle.glowAfterRadius
                : charStyle.glowBeforeRadius;
            const int radius = std::max(
                0, static_cast<int>(std::lround(requestedRadius))
            );
            if (radius <= 0) {
                return;
            }
            // glow 的模糊输入需要独立图像：渐变飾り用 CPU 栅格化的渐变位图
            // 经 Composite(SOURCE_IN) 与位图 Alpha 相乘；纯色 / 贴图回落到
            // ColorMatrix 主色（贴图模式与 shadow 的画刷路径存在差异）。
            Microsoft::WRL::ComPtr<ID2D1Image> tintOutput;
            ID2D1Bitmap1 *gradientRaster = decorGradientBitmap(
                paint, mainPaintBounds(paint, ch.styleIndex), ch.bitmapRect, pixelW, pixelH
            );
            if (gradientRaster != nullptr) {
                ID2D1Effect *composite = acquireDecorEffect(
                    CLSID_D2D1Composite,
                    impl_->decorCompositeEffectPool,
                    impl_->decorCompositeEffectInUse,
                    "ID2D1DeviceContext::CreateEffect(bitmap guide decor composite)"
                );
                checkHr(
                    composite->SetValue(
                        D2D1_COMPOSITE_PROP_MODE,
                        D2D1_COMPOSITE_MODE_SOURCE_IN
                    ),
                    "ID2D1Effect::SetValue(bitmap guide decor composite)",
                    device_
                );
                // SOURCE_IN 保留 source：Input 1 = source（渐变栅格）、
                // Input 0 = destination（位图 Alpha）。接反会把位图自身的
                // 颜色当剪影（探针：绿色头像会把光晕染成绿色）。
                composite->SetInput(0, bitmap);
                composite->SetInput(1, gradientRaster);
                composite->GetOutput(tintOutput.ReleaseAndGetAddressOf());
                if (opacity < 1.0f) {
                    // Like the solid tint below, the halo fades with the
                    // guide's character/line opacity.
                    ID2D1Effect *fade = acquireDecorEffect(
                        CLSID_D2D1ColorMatrix,
                        impl_->decorTintEffectPool,
                        impl_->decorTintEffectInUse,
                        "ID2D1DeviceContext::CreateEffect(bitmap guide decor fade)"
                    );
                    const auto fadeMatrix = D2D1::Matrix5x4F(
                        1.0f, 0.0f, 0.0f, 0.0f,
                        0.0f, 1.0f, 0.0f, 0.0f,
                        0.0f, 0.0f, 1.0f, 0.0f,
                        0.0f, 0.0f, 0.0f, opacity,
                        0.0f, 0.0f, 0.0f, 0.0f
                    );
                    checkHr(
                        fade->SetValue(
                            D2D1_COLORMATRIX_PROP_COLOR_MATRIX, fadeMatrix
                        ),
                        "ID2D1Effect::SetValue(bitmap guide decor fade)",
                        device_
                    );
                    checkHr(
                        fade->SetValue(
                            D2D1_COLORMATRIX_PROP_ALPHA_MODE,
                            D2D1_COLORMATRIX_ALPHA_MODE_PREMULTIPLIED
                        ),
                        "ID2D1Effect::SetValue(bitmap guide decor fade mode)",
                        device_
                    );
                    fade->SetInput(0, tintOutput.Get());
                    fade->GetOutput(tintOutput.ReleaseAndGetAddressOf());
                }
            } else {
                ID2D1Effect *tint = acquireDecorEffect(
                    CLSID_D2D1ColorMatrix,
                    impl_->decorTintEffectPool,
                    impl_->decorTintEffectInUse,
                    "ID2D1DeviceContext::CreateEffect(bitmap guide decor tint)"
                );
                // 行 = 输入 R/G/B/A/1，列 = 输出 RGBA：RGB 取飾り色常量、
                // A 保留位图 Alpha（× 本次绘制透明度）。PREMULTIPLIED 模式下
                // 效果对矩阵输出做预乘回转换——直通输出 decor×a 才是正确的
                // 剪影染色；STRAIGHT 模式不回转换，非黑颜色会被当作预乘值
                // 过亮失真（黑色对预乘不变，唯一"看起来对"的颜色）。
                const auto matrix = D2D1::Matrix5x4F(
                    0.0f, 0.0f, 0.0f, 0.0f,
                    0.0f, 0.0f, 0.0f, 0.0f,
                    0.0f, 0.0f, 0.0f, 0.0f,
                    0.0f, 0.0f, 0.0f, opacity,
                    decor.red / 255.0f, decor.green / 255.0f,
                    decor.blue / 255.0f, 0.0f
                );
                checkHr(
                    tint->SetValue(
                        D2D1_COLORMATRIX_PROP_COLOR_MATRIX, matrix
                    ),
                    "ID2D1Effect::SetValue(bitmap guide decor matrix)",
                    device_
                );
                checkHr(
                    tint->SetValue(
                        D2D1_COLORMATRIX_PROP_ALPHA_MODE,
                        D2D1_COLORMATRIX_ALPHA_MODE_PREMULTIPLIED
                    ),
                    "ID2D1Effect::SetValue(bitmap guide decor alpha mode)",
                    device_
                );
                tint->SetInput(0, bitmap);
                tint->GetOutput(tintOutput.ReleaseAndGetAddressOf());
            }
            ID2D1Effect *blur = acquireDecorEffect(
                CLSID_D2D1GaussianBlur,
                impl_->decorBlurEffectPool,
                impl_->decorBlurEffectInUse,
                "ID2D1DeviceContext::CreateEffect(bitmap guide decor blur)"
            );
            blur->SetInput(0, tintOutput.Get());
            // 半径是设备像素；效果输入是原始分辨率图片，sigma 随缩放折算，
            // 与 Painter 在设备空间模糊的结果一致。DrawImage 只有
            // targetPoint 重载，缩放通过临时世界变换完成。
            D2D1_MATRIX_3X2_F previousTransform = D2D1::Matrix3x2F::Identity();
            context->GetTransform(&previousTransform);
            const float scaleX = rectW / pixelW;
            const float scaleY = rectH / pixelH;
            const float padDevice = std::ceil(radius * 3.5f) + 2.0f;
            const float padNative = padDevice / std::max(scaleX, 0.0001f);
            const int passes = std::clamp(
                charStyle.glowConcentrationForState(wiped), 0, 2
            ) + 1;
            context->SetTransform(
                D2D1::Matrix3x2F::Scale(scaleX, scaleY)
                    * D2D1::Matrix3x2F::Translation(
                        ch.bitmapRect.left - padDevice,
                        ch.bitmapRect.top - padDevice
                    )
                    * previousTransform
            );
            for (int index = 0; index < passes; ++index) {
                const float sigma = std::max(
                    0.0f,
                    static_cast<float>(
                        radius - index * radius / passes
                    ) / std::max(scaleX, 0.0001f)
                );
                checkHr(
                    blur->SetValue(
                        D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION, sigma
                    ),
                    "ID2D1Effect::SetValue(bitmap guide decor sigma)",
                    device_
                );
                context->DrawImage(
                    blur,
                    D2D1::Point2F(0.0f, 0.0f),
                    D2D1::RectF(
                        -padNative,
                        -padNative,
                        pixelW + padNative,
                        pixelH + padNative
                    ),
                    D2D1_INTERPOLATION_MODE_LINEAR,
                    D2D1_COMPOSITE_MODE_SOURCE_OVER
                );
            }
            context->SetTransform(previousTransform);
        };
        auto drawBitmapGuidePart = [&](std::size_t charIndex, bool after,
                                       bool wipeClipped) {
            restoreRealizationBaseTransform();
            if (charIndex >= line->chars.size()) {
                return;
            }
            const Impl::CachedChar &ch = line->chars[charIndex];
            if (!ch.bitmapGuide.has_value()) {
                return;
            }
            if (after && ch.bitmapGuide->afterPath.empty()) {
                return;
            }
            ID2D1Bitmap1 *bitmap = bitmapImageForGuide(*ch.bitmapGuide, after);
            if (bitmap == nullptr) {
                return;
            }
            const float opacity = globalOpacity * characterOpacityAt(charIndex);
            if (opacity <= 0.0f) {
                return;
            }
            // Wipe-capable avatars are a strict two-sided mask: the before
            // image stays only on the unsung side of the wipe edge (it must
            // not remain composited under a partly transparent after image).
            // The per-char phase path already clips both sides; this branch
            // matters for the legacy stack, whose before pass is unclipped.
            // A Wiping-phase caller passes wipeClipped=true: the outer clip is
            // already the aliased physical-pixel partition, and nesting this
            // antialiased line-level clip would put the 25% seam back on the
            // before image's front column.
            if (!after && !wipeClipped && !ch.bitmapGuide->afterPath.empty()) {
                if (mainWipeComplete) {
                    return;
                }
                if (hasAfterWipe) {
                    const D2D1_RECT_F beforeClip = style.vertical
                        ? (reverseVertical
                            ? D2D1::RectF(
                                line->bounds.left - geometryPad,
                                line->fillBounds.top - geometryPad,
                                line->bounds.right + geometryPad,
                                wipeEdge
                            )
                            : D2D1::RectF(
                                line->bounds.left - geometryPad, wipeEdge,
                                line->bounds.right + geometryPad,
                                line->fillBounds.bottom + geometryPad
                            ))
                        : (rtl
                            ? D2D1::RectF(
                                line->bounds.left - geometryPad, fullWipeClipTop,
                                wipeEdge, fullWipeClipBottom
                            )
                            : D2D1::RectF(
                                wipeEdge, fullWipeClipTop,
                                line->bounds.right + geometryPad, fullWipeClipBottom
                            ));
                    pushAxisAlignedClip(
                        beforeClip, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                    );
                    drawBitmapGuideDecor(ch, bitmap, after, opacity);
                    context->DrawBitmap(
                        bitmap,
                        ch.bitmapRect,
                        opacity,
                        D2D1_INTERPOLATION_MODE_LINEAR,
                        nullptr
                    );
                    context->PopAxisAlignedClip();
                    return;
                }
            }
            drawBitmapGuideDecor(ch, bitmap, after, opacity);
            context->DrawBitmap(
                bitmap,
                ch.bitmapRect,
                opacity,
                D2D1_INTERPOLATION_MODE_LINEAR,
                nullptr
            );
        };
        auto rubyWipeEdgeAt = [&](const Impl::CachedRuby &ruby) {
            float edge = style.vertical
                ? (reverseVertical ? ruby.bounds.bottom : ruby.bounds.top)
                : (rtl ? ruby.bounds.right : ruby.bounds.left);
            for (const Impl::CachedChar &ch : ruby.chars) {
                if (tMs < wipeStartMs(ch)) {
                    break;
                }
                edge = wipeCoordinateAt(ch);
                if (tMs <= wipeEndMs(ch)) {
                    break;
                }
            }
            return edge;
        };
        auto rubyWipeComplete = [&](const Impl::CachedRuby &ruby) {
            return !ruby.chars.empty()
                && std::all_of(
                    ruby.chars.begin(), ruby.chars.end(),
                    [&](const Impl::CachedChar &ch) { return tMs >= wipeEndMs(ch); }
                );
        };
        auto rubyWipePhaseAt = [&](const Impl::CachedRuby &ruby) {
            if (ruby.chars.empty()) {
                return N3WipePhase::Before;
            }
            const bool allBefore = std::all_of(
                ruby.chars.begin(), ruby.chars.end(),
                [&](const Impl::CachedChar &ch) { return tMs <= wipeStartMs(ch); }
            );
            if (allBefore) {
                return N3WipePhase::Before;
            }
            return rubyWipeComplete(ruby)
                ? N3WipePhase::After
                : N3WipePhase::Wiping;
        };
        auto rubyUnitWipeComplete = [&](const Impl::CachedRuby &ruby,
                                        std::size_t unitIndex) {
            return unitIndex < ruby.chars.size()
                && tMs >= wipeEndMs(ruby.chars[unitIndex]);
        };
        auto rubyUnitWipePhaseAt = [&](const Impl::CachedRuby &ruby,
                                       std::size_t unitIndex) {
            if (unitIndex >= ruby.chars.size()) {
                return N3WipePhase::Before;
            }
            const Impl::CachedChar &unit = ruby.chars[unitIndex];
            return tMs <= wipeStartMs(unit)
                ? N3WipePhase::Before
                : (tMs >= wipeEndMs(unit)
                    ? N3WipePhase::After
                    : N3WipePhase::Wiping);
        };
        auto rubyPhaseVisible = [&](const Impl::CachedRuby &ruby,
                                    float edge, bool after) {
            if (style.vertical) {
                return reverseVertical
                    ? (after ? edge < ruby.bounds.bottom : edge > ruby.bounds.top)
                    : (after ? edge > ruby.bounds.top : edge < ruby.bounds.bottom);
            }
            if (rtl) {
                return after ? edge < ruby.bounds.right : edge > ruby.bounds.left;
            }
            return after ? edge > ruby.bounds.left : edge < ruby.bounds.right;
        };
        auto rubyStyleFor = [&](int styleIndex) -> const TextStyle & {
            return styleIndex >= 0
                && styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(styleIndex)]
                : style;
        };

        // Glow sources are authored in line-local coordinates and written to
        // the scene-sized scratch after the line translation. Clamp requested
        // effect output to the scratch in the same local coordinate system.
        const D2D1_RECT_F glowCanvasRect = D2D1::RectF(
            -dx,
            -dy,
            static_cast<float>(scene.width) - dx,
            static_cast<float>(scene.height) - dy
        );
        const auto clampGlowRect = [&](const D2D1_RECT_F &rect) {
            return D2D1::RectF(
                std::max(rect.left, glowCanvasRect.left),
                std::max(rect.top, glowCanvasRect.top),
                std::min(rect.right, glowCanvasRect.right),
                std::min(rect.bottom, glowCanvasRect.bottom)
            );
        };
        const auto glowOutputRect = [&] (
            const D2D1_RECT_F &content,
            float sourceWidth,
            int radius
        ) {
            const float expansion = sourceWidth + 3.0f * radius + 16.0f;
            const D2D1_RECT_F expanded = expandedRect(content, expansion);
            return impl_->glowDirtyRectEnabled
                ? clampGlowRect(expanded)
                : expanded;
        };
        // 整字放大（zoom_pulse）行的字形在唱字期间按峰值（可配置
        // 100%~200%）绕自身中心放大后才画进发光源，而下面三处 content
        // 都是静态墨迹包络；utopia 过冲（1.15/1.3×）时代的余量在峰值
        // 开放到 2.00× 后不够，放大字形会越出 sourceRect 被发光 scratch
        // 硬裁切（Painter 侧发光图跟随字符变换整体贴图、不裁——两后端
        // 在大峰值下分叉）。按 (peak-1)×包络高四边外扩：垂直需求 ≈
        // (peak-1)×半行高，水平边缘字的生长 ≤ (peak-1)×半字宽（≤ 半行
        // 高），各留一倍余量。
        const auto zoomPulseGlowContent = [&](D2D1_RECT_F content) {
            if (!line->zoomPulseEnabled) {
                return content;
            }
            const float peak = std::clamp(
                line->style.zoomPulsePeakPct, 100, 200
            ) / 100.0f;
            const float growth = (peak - 1.0f) * (content.bottom - content.top);
            return expandedRect(content, growth);
        };
        const auto glowClearBounds = [&] (
            const D2D1_RECT_F &sourceRect,
            int radius
        ) {
            const float expansion = 3.0f * radius + 16.0f;
            const D2D1_RECT_F expanded = expandedRect(sourceRect, expansion);
            if (!impl_->glowDirtyRectEnabled) {
                return expanded;
            }
            const D2D1_RECT_F clamped = clampGlowRect(expanded);
            // Keep the cropped target origin on the same device-pixel grid as
            // the full-scene scratch. Otherwise a fractional crop origin can
            // shift Direct2D antialias coverage even when the algebraic
            // source/destination rectangles cancel out.
            return D2D1::RectF(
                std::floor(clamped.left + dx) - dx,
                std::floor(clamped.top + dy) - dy,
                std::ceil(clamped.right + dx) - dx,
                std::ceil(clamped.bottom + dy) - dy
            );
        };

        const auto glowStart = Clock::now();
        struct MainGlowLayer {
            ID2D1Bitmap1 *source = nullptr;
            ID2D1Effect *blur = nullptr;
            std::vector<int> sigmas;
            D2D1_RECT_F sourceRect{};
            D2D1_RECT_F effectRect{};
        };
        std::vector<MainGlowLayer> mainGlowLayers;
        const std::string beforeDecorationKind =
            style.decorationKindForState(false);
        const std::string afterDecorationKind =
            style.decorationKindForState(true);
        if ((beforeDecorationKind == "glow"
                || afterDecorationKind == "glow")
            && !line->hasInlineStyles) {
            // 走字前/走字后装饰类型、发光半径或浓度不同时按状态拆成两个
            // source：每层用自己的人轮廓笔宽、半径与 sigma 阶梯（对应
            // Painter 经 karaoke_glow_states_differ 的拆层）。完全一致则
            // 保持 N3 DrawOneLineDecorBlurMulti 的合并单源。
            const bool beforeGlow = beforeDecorationKind == "glow";
            const bool afterGlow = afterDecorationKind == "glow";
            const int beforeRadius = beforeGlow
                ? std::max(0, static_cast<int>(std::lround(style.glowBeforeRadius)))
                : 0;
            const int afterRadius = afterGlow
                ? std::max(0, static_cast<int>(std::lround(style.glowAfterRadius)))
                : 0;
            const int beforeConcentration =
                style.glowConcentrationForState(false);
            const int afterConcentration =
                style.glowConcentrationForState(true);
            const bool splitGlowStates =
                beforeGlow != afterGlow
                || beforeRadius != afterRadius
                || beforeConcentration != afterConcentration;
            for (int stateIndex = 0; stateIndex < (splitGlowStates ? 2 : 1);
                 ++stateIndex) {
                const bool stateAfter = splitGlowStates && stateIndex == 1;
                const bool stateGlow = stateAfter ? afterGlow : beforeGlow;
                const bool *stateOnly = splitGlowStates ? &stateAfter : nullptr;
                const int radius = stateAfter ? afterRadius : beforeRadius;
                const int concentration = stateAfter
                    ? afterConcentration
                    : beforeConcentration;
                if (!stateGlow || radius <= 0 || concentration < 0) {
                    // 该状态不是发光、半径为 0 或浓度关闭：完全没有光晕
                    // （与 Painter 的 effective decoration kind 一致）。
                    continue;
                }
                if (stateOnly != nullptr) {
                    const bool hasVisibleSource = std::any_of(
                        line->chars.begin(), line->chars.end(),
                        [&](const Impl::CachedChar &ch) {
                            const std::size_t charIndex = static_cast<std::size_t>(
                                &ch - line->chars.data()
                            );
                            if (!charUsesGroupedGlowAt(charIndex)
                                || charGeometryAt(charIndex) == nullptr) {
                                return false;
                            }
                            const N3WipePhase phase = wipePhaseAt(
                                line->chars, charIndex
                            );
                            return stateAfter
                                ? phase != N3WipePhase::Before
                                : phase != N3WipePhase::After;
                        }
                    );
                    if (!hasVisibleSource) {
                        continue;
                    }
                }
                MainGlowLayer layer;
                const float sourceWidth = std::max(0.0f, style.strokeWidth)
                    + (style.stroke2Width > 0.0f ? style.stroke2Width : 0.0f)
                    + static_cast<float>(radius);
                // Restrict the scratch clear and, at composite time, the blur
                // evaluation to the line's neighbourhood; Direct2D effects only
                // process the input needed for the requested output rectangle.
                const D2D1_RECT_F glowContent = zoomPulseGlowContent(unionRect(
                    line->bounds, line->fillBounds
                ));
                layer.sourceRect = glowOutputRect(
                    glowContent, sourceWidth, radius
                );
                count(
                    frameDiagnostics.glowSourceAreaPx,
                    rectAreaPx(layer.sourceRect)
                );
                const D2D1_RECT_F glowClearRect = glowClearBounds(
                    layer.sourceRect, radius
                );
                layer.source = acquireGlowScratch(
                    glowClearRect.right - glowClearRect.left,
                    glowClearRect.bottom - glowClearRect.top
                );
                layer.blur = acquireGlowEffect();
                layer.effectRect = impl_->glowDirtyRectEnabled
                    ? D2D1::RectF(
                        layer.sourceRect.left - glowClearRect.left,
                        layer.sourceRect.top - glowClearRect.top,
                        layer.sourceRect.right - glowClearRect.left,
                        layer.sourceRect.bottom - glowClearRect.top
                    )
                    : D2D1::RectF(
                        layer.sourceRect.left + dx,
                        layer.sourceRect.top + dy,
                        layer.sourceRect.right + dx,
                        layer.sourceRect.bottom + dy
                    );
                context->SetTarget(layer.source);
                context->SetTransform(
                    impl_->glowDirtyRectEnabled
                        ? D2D1::Matrix3x2F::Translation(
                            -glowClearRect.left, -glowClearRect.top
                        )
                        : D2D1::Matrix3x2F::Translation(dx, dy)
                );
                context->BeginDraw();
                // The pooled bitmap can be larger than this frame's requested
                // crop. Clear the whole target before installing the local clip;
                // otherwise GaussianBlur may sample stale pixels just outside the
                // crop and make output depend on this worker's previous frame.
                context->Clear(D2D1::ColorF(0.0f, 0.0f));
                pushAxisAlignedClip(
                    glowClearRect, D2D1_ANTIALIAS_MODE_ALIASED
                );
                const auto drawGlowPart = [&](std::size_t index, bool after) {
                    if (!charUsesGroupedGlowAt(index)) {
                        return;
                    }
                    ID2D1Geometry *geometry = charGeometryAt(index);
                    if (geometry == nullptr) {
                        return;
                    }
                    ID2D1Brush *brush = after ? afterDecor.Get() : beforeDecor.Get();
                    brush->SetOpacity(
                        globalOpacity * characterOpacityAt(index)
                    );
                    context->DrawGeometry(geometry, brush, sourceWidth);
                };
                const auto pushGlowClip = [&](std::size_t index, bool after) {
                    float edge = delegatedWipeCoordinateAt(line->chars, index);
                    D2D1_RECT_F bounds = line->bounds;
                    if (useUtopiaTransition) {
                        const auto animated = utopiaCharWipe(index);
                        bounds = animated.first;
                        edge = animated.second;
                    }
                    const float pad = sourceWidth + 4.0f;
                    // Same pixel-partition rule as the body: two antialiased
                    // complementary clips lose up to 25% coverage where they
                    // meet, which a blurred glow turns into a visible dark
                    // band travelling with the front.
                    pushAxisAlignedClip(
                        directionalWipeClip(bounds, edge, pad, after),
                        D2D1_ANTIALIAS_MODE_ALIASED
                    );
                };
                const auto drawGlowPhase = [&](std::size_t index, N3WipePhase phase) {
                    if (phase != N3WipePhase::Wiping) {
                        const bool after = phase == N3WipePhase::After;
                        if (stateOnly != nullptr && *stateOnly != after) {
                            return;
                        }
                        drawGlowPart(index, after);
                        return;
                    }
                    if (stateOnly == nullptr) {
                        pushGlowClip(index, false);
                        drawGlowPart(index, false);
                        context->PopAxisAlignedClip();
                        pushGlowClip(index, true);
                        drawGlowPart(index, true);
                        context->PopAxisAlignedClip();
                        return;
                    }
                    pushGlowClip(index, *stateOnly);
                    drawGlowPart(index, *stateOnly);
                    context->PopAxisAlignedClip();
                };
                for (std::size_t reverse = line->chars.size(); reverse > 0; --reverse) {
                    const std::size_t index = reverse - 1;
                    if (wipePhaseAt(line->chars, index) == N3WipePhase::Before) {
                        drawGlowPhase(index, N3WipePhase::Before);
                    }
                }
                for (std::size_t index = 0; index < line->chars.size(); ++index) {
                    if (wipePhaseAt(line->chars, index) == N3WipePhase::After) {
                        drawGlowPhase(index, N3WipePhase::After);
                    }
                }
                for (std::size_t index = 0; index < line->chars.size(); ++index) {
                    if (wipePhaseAt(line->chars, index) == N3WipePhase::Wiping) {
                        drawGlowPhase(index, N3WipePhase::Wiping);
                    }
                }
                context->PopAxisAlignedClip();
                endDrawMeasured(
                    "ID2D1DeviceContext::EndDraw(glow source)",
                    frameDiagnostics.endDrawGlowSourceMs,
                    frameDiagnostics.endDrawGlowSourceCount
                );
                layer.blur->SetInput(0, layer.source);

                // N3 DrawOneLineDecorBlurMulti: N = BlurLevel + 1 and
                // sigma_i = R - floor(i * R / N). Equal radii keep the exact
                // combined source; split states ladder from their own radius.
                const int passes = std::clamp(concentration, 0, 2) + 1;
                for (int index = 0; index < passes; ++index) {
                    layer.sigmas.push_back(radius - index * radius / passes);
                }
                mainGlowLayers.push_back(std::move(layer));
            }
        }

        struct RubyGlowLayer {
            ID2D1Bitmap1 *source = nullptr;
            ID2D1Effect *blur = nullptr;
            std::vector<int> sigmas;
            D2D1_MATRIX_3X2_F transform = D2D1::Matrix3x2F::Identity();
            bool hasTransform = false;
            D2D1_RECT_F sourceRect{};
            D2D1_RECT_F effectRect{};
        };
        std::vector<RubyGlowLayer> rubyGlowLayers;
        // Grouped layers (rubyOnly < 0) collect every unit whose animation is
        // identity this frame into one source per ruby style and wipe colour.
        // Units animating this frame keep the Painter blur-then-transform
        // semantics through dedicated per-ruby/per-unit layers.
        auto appendRubyGlowLayer = [&](int styleIndex, bool after,
                                       int rubyOnly, int unitOnly) {
            const TextStyle &rubyStyle = rubyStyleFor(styleIndex);
            const std::string rubyDecorationKind =
                rubyStyle.rubyDecorationKindForState(after);
            const int rubyConcentration =
                rubyStyle.rubyGlowConcentrationForState(after);
            const float requestedRadius = after
                ? rubyStyle.rubyGlowAfterRadius
                : rubyStyle.rubyGlowBeforeRadius;
            const int radius = std::max(
                0, static_cast<int>(std::lround(requestedRadius))
            );
            const bool hasVisibleSource = std::any_of(
                line->rubies.begin(), line->rubies.end(),
                [&](const Impl::CachedRuby &ruby) {
                    const int rubyIndex = static_cast<int>(&ruby - line->rubies.data());
                    const bool selected = (rubyOnly < 0 || rubyIndex == rubyOnly);
                    if (!selected || ruby.styleIndex != styleIndex) {
                        return false;
                    }
                    for (std::size_t unitIndex = 0;
                         unitIndex < ruby.geometries.size(); ++unitIndex) {
                        if ((unitOnly >= 0
                                && static_cast<int>(unitIndex) != unitOnly)
                            || (rubyOnly < 0
                                && !rubyUnitUsesGroupedGlowAt(ruby, unitIndex))
                            || rubyUnitOpacityAt(ruby, unitIndex) <= 0.0f) {
                            continue;
                        }
                        const N3WipePhase phase = useUtopiaTransition
                            ? rubyUnitWipePhaseAt(ruby, unitIndex)
                            : rubyWipePhaseAt(ruby);
                        if (after
                                ? phase != N3WipePhase::Before
                                : phase != N3WipePhase::After) {
                            return true;
                        }
                    }
                    return false;
                }
            );
            if (rubyDecorationKind != "glow"
                || radius <= 0
                || rubyConcentration < 0
                || !hasVisibleSource) {
                return;
            }
            RubyGlowLayer layer;
            if ((spinDirection != 0 || dripDirection != 0 || useUtopiaTransition)
                && rubyOnly >= 0) {
                const Impl::CachedRuby &ruby = line->rubies[
                    static_cast<std::size_t>(rubyOnly)
                ];
                const CharacterAnimationState animationState = unitOnly >= 0
                    ? rubyUnitAnimationAt(ruby, static_cast<std::size_t>(unitOnly))
                    : rubyUnitAnimationAt(ruby, 0);
                layer.transform = D2D1::Matrix3x2F::Translation(-dx, -dy)
                    * animationState.matrix
                    * D2D1::Matrix3x2F::Translation(dx, dy);
                layer.hasTransform = animationState.transformed;
            }
            const float sourceWidth = std::max(0.0f, rubyStyle.rubyStrokeWidth)
                + (rubyStyle.rubyStroke2Width > 0.0f
                    ? rubyStyle.rubyStroke2Width
                    : 0.0f)
                + static_cast<float>(radius);
            const float pad = sourceWidth * 0.5f + radius * 3.0f + 2.0f;
            bool hasContent = false;
            D2D1_RECT_F content{};
            for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
                const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
                if ((rubyOnly >= 0 && static_cast<int>(rubyIndex) != rubyOnly)
                    || ruby.styleIndex != styleIndex) {
                    continue;
                }
                content = hasContent
                    ? unionRect(content, ruby.bounds)
                    : ruby.bounds;
                hasContent = true;
            }
            if (!hasContent) {
                return;
            }
            // 注音单元与主文字同乘整字放大缩放（绕单元中心），同口径外扩。
            content = zoomPulseGlowContent(content);
            layer.sourceRect = glowOutputRect(
                content, sourceWidth, radius
            );
            count(
                frameDiagnostics.glowSourceAreaPx,
                rectAreaPx(layer.sourceRect)
            );
            const D2D1_RECT_F clearRect = glowClearBounds(
                layer.sourceRect, radius
            );
            layer.source = acquireGlowScratch(
                clearRect.right - clearRect.left,
                clearRect.bottom - clearRect.top
            );
            layer.blur = acquireGlowEffect();
            layer.effectRect = impl_->glowDirtyRectEnabled
                ? D2D1::RectF(
                    layer.sourceRect.left - clearRect.left,
                    layer.sourceRect.top - clearRect.top,
                    layer.sourceRect.right - clearRect.left,
                    layer.sourceRect.bottom - clearRect.top
                )
                : D2D1::RectF(
                    layer.sourceRect.left + dx,
                    layer.sourceRect.top + dy,
                    layer.sourceRect.right + dx,
                    layer.sourceRect.bottom + dy
                );
            context->SetTarget(layer.source);
            context->SetTransform(
                impl_->glowDirtyRectEnabled
                    ? D2D1::Matrix3x2F::Translation(
                        -clearRect.left, -clearRect.top
                    )
                    : D2D1::Matrix3x2F::Translation(dx, dy)
            );
            context->BeginDraw();
            context->Clear(D2D1::ColorF(0.0f, 0.0f));
            pushAxisAlignedClip(
                clearRect, D2D1_ANTIALIAS_MODE_ALIASED
            );
            for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
                const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
                if ((rubyOnly >= 0 && static_cast<int>(rubyIndex) != rubyOnly)
                    || ruby.styleIndex != styleIndex) {
                    continue;
                }
                Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrush(
                    after
                        ? rubyStyle.rubyAfterDecorPaint
                        : rubyStyle.rubyBeforeDecorPaint,
                    rubyPaintBounds(
                        after
                            ? rubyStyle.rubyAfterDecorPaint
                            : rubyStyle.rubyBeforeDecorPaint,
                        ruby.fillBounds,
                        ruby.horizontalFillBounds
                    ),
                    after ? rubyStyle.rubyAfterDecor : rubyStyle.rubyBeforeDecor
                );
                for (std::size_t geometryIndex = 0;
                     geometryIndex < ruby.geometries.size(); ++geometryIndex) {
                    if ((unitOnly >= 0
                            && static_cast<int>(geometryIndex) != unitOnly)
                        || (rubyOnly < 0
                            && !rubyUnitUsesGroupedGlowAt(
                                ruby, geometryIndex
                            ))) {
                        continue;
                    }
                    ID2D1Geometry *geometry = rubyOnly < 0
                        ? rubyGeometryAt(rubyIndex, geometryIndex)
                        : ruby.geometries[geometryIndex].Get();
                    if (geometry == nullptr) {
                        continue;
                    }
                    D2D1_RECT_F phaseBounds = ruby.bounds;
                    float edge = rubyWipeEdgeAt(ruby);
                    const N3WipePhase phase = useUtopiaTransition
                        ? rubyUnitWipePhaseAt(ruby, geometryIndex)
                        : rubyWipePhaseAt(ruby);
                    if ((phase == N3WipePhase::Before && after)
                        || (phase == N3WipePhase::After && !after)) {
                        continue;
                    }
                    if (useUtopiaTransition) {
                        const auto animated = utopiaRubyUnitWipe(
                            ruby, rubyIndex, geometryIndex, rubyStyle
                        );
                        phaseBounds = animated.first;
                        edge = animated.second;
                    }
                    const D2D1_RECT_F clip = directionalWipeClip(
                        phaseBounds, edge, pad, after
                    );
                    if (phase == N3WipePhase::Wiping) {
                        // Pixel-partition the front instead of letting two
                        // complementary antialiased clips cover the seam at
                        // ~75% (see pushMainWipeClip).
                        pushAxisAlignedClip(
                            clip, D2D1_ANTIALIAS_MODE_ALIASED
                        );
                    }
                    brush->SetOpacity(
                        globalOpacity * rubyUnitOpacityAt(
                            ruby, geometryIndex
                        )
                    );
                    context->DrawGeometry(
                        geometry, brush.Get(), sourceWidth
                    );
                    if (phase == N3WipePhase::Wiping) {
                        context->PopAxisAlignedClip();
                    }
                }
            }
            context->PopAxisAlignedClip();
            endDrawMeasured(
                "ID2D1DeviceContext::EndDraw(ruby glow source)",
                frameDiagnostics.endDrawRubyGlowSourceMs,
                frameDiagnostics.endDrawRubyGlowSourceCount
            );
            layer.blur->SetInput(0, layer.source);
            const int passes = std::clamp(
                rubyConcentration, 0, 2
            ) + 1;
            for (int index = 0; index < passes; ++index) {
                layer.sigmas.push_back(radius - index * radius / passes);
            }
            rubyGlowLayers.push_back(std::move(layer));
        };
        std::vector<int> rubyStyleIndices;
        for (const Impl::CachedRuby &ruby : line->rubies) {
            if (std::find(
                    rubyStyleIndices.begin(), rubyStyleIndices.end(), ruby.styleIndex
                ) == rubyStyleIndices.end()) {
                rubyStyleIndices.push_back(ruby.styleIndex);
            }
        }
        for (int styleIndex : rubyStyleIndices) {
            appendRubyGlowLayer(styleIndex, false, -1, -1);
            appendRubyGlowLayer(styleIndex, true, -1, -1);
        }
        if (useUtopiaTransition || dripDirection != 0) {
            for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
                const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
                for (std::size_t unitIndex = 0;
                     unitIndex < ruby.geometries.size(); ++unitIndex) {
                    if (!rubyUnitTransformed(ruby, unitIndex)
                        || rubyUnitUsesGroupedGlowAt(ruby, unitIndex)) {
                        continue;
                    }
                    appendRubyGlowLayer(
                        ruby.styleIndex, false,
                        static_cast<int>(rubyIndex), static_cast<int>(unitIndex)
                    );
                    appendRubyGlowLayer(
                        ruby.styleIndex, true,
                        static_cast<int>(rubyIndex), static_cast<int>(unitIndex)
                    );
                }
            }
        } else if (spinDirection != 0) {
            for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
                const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
                if (rubyFadeOpacityAt(ruby) >= 1.0f
                    || rubyFadeOpacityAt(ruby) <= 0.0f) {
                    continue;
                }
                appendRubyGlowLayer(
                    ruby.styleIndex, false, static_cast<int>(rubyIndex), -1
                );
                appendRubyGlowLayer(
                    ruby.styleIndex, true, static_cast<int>(rubyIndex), -1
                );
            }
        }

        struct InlineGlowLayer {
            ID2D1Bitmap1 *source = nullptr;
            ID2D1Effect *blur = nullptr;
            std::vector<int> sigmas;
            D2D1_MATRIX_3X2_F transform = D2D1::Matrix3x2F::Identity();
            bool hasTransform = false;
            D2D1_RECT_F sourceRect{};
            D2D1_RECT_F effectRect{};
            // 稳态模糊缓存命中：cachedOwned 持引用计数保活（条目在合成
            // 前被 LRU 驱逐也不悬垂），合成走单次 DrawBitmap。
            Microsoft::WRL::ComPtr<ID2D1Bitmap1> cachedOwned;
        };
        std::vector<InlineGlowLayer> inlineGlowLayers;
        // Grouped layers (charOnly < 0) collect every character whose
        // animation is identity this frame into one source per inline style
        // and wipe colour. Characters animating this frame keep the Painter
        // blur-then-transform semantics through per-character layers.
        auto appendInlineGlowLayer = [&](int styleIndex, bool after, int charOnly) {
            const TextStyle &charStyle = styleIndex >= 0
                && styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(styleIndex)]
                : style;
            const int radius = std::max(
                0,
                static_cast<int>(std::lround(
                    after ? charStyle.glowAfterRadius : charStyle.glowBeforeRadius
                ))
            );
            // Source visibility follows the per-character wipe phase, like the
            // body path. The retired reach test compared the line-wide
            // wipeEdge against ch.left/right, but a character's wipe-left
            // (ink minus primary edge / 2) lies left of line->bounds.left, so
            // the first character never counted as unreached and its
            // after-glow source leaked a blurred sliver through the whole
            // lead-in (utopia was clean because its branch already used the
            // phase check below).
            const bool hasVisibleSource = std::any_of(
                line->chars.begin(), line->chars.end(),
                [&](const Impl::CachedChar &ch) {
                    const std::size_t charIndex = static_cast<std::size_t>(
                        &ch - line->chars.data()
                    );
                    if ((charOnly >= 0
                            && static_cast<int>(charIndex) != charOnly)
                        || ch.styleIndex != styleIndex) {
                        return false;
                    }
                    if (charOnly >= 0) {
                        if (!ch.geometry) {
                            return false;
                        }
                        const N3WipePhase phase = wipePhaseAt(
                            line->chars, charIndex
                        );
                        return after
                            ? phase != N3WipePhase::Before
                            : phase != N3WipePhase::After;
                    }
                    if (!charUsesGroupedGlowAt(charIndex)
                        || charGeometryAt(charIndex) == nullptr) {
                        return false;
                    }
                    const N3WipePhase phase = wipePhaseAt(
                        line->chars, charIndex
                    );
                    return after
                        ? phase != N3WipePhase::Before
                        : phase != N3WipePhase::After;
                }
            );
            if (charStyle.decorationKindForState(after) != "glow"
                || radius <= 0
                || charStyle.glowConcentrationForState(after) < 0
                || !hasVisibleSource) {
                return;
            }
            InlineGlowLayer layer;
            // ---- 稳态模糊缓存（KROK_SUBTITLE_GPU_GLOW_CACHE=0 关闭）----
            // 只缓存编组层（charOnly<0）；逐字层属于正在动画的字（Wiping
            // 裁剪前沿逐帧移动）。签名覆盖该样式的【全部】字（含离开编组
            // 的），否则成员变化不会失效。变换在合成期施加，源与模糊结果
            // 跟变换无关，utopia 编组层同样可命中。
            bool cacheable = impl_->glowBlurCacheEnabled && charOnly < 0;
            std::uint64_t signature = 0;
            if (cacheable) {
                const auto mixValue = [&signature](std::uint64_t value) {
                    signature = signature * 0x9E3779B97F4A7C15ULL ^ value;
                };
                const auto mixFloat = [&mixValue](float value) {
                    std::uint32_t bits = 0;
                    std::memcpy(&bits, &value, sizeof(bits));
                    mixValue(bits);
                };
                mixFloat(globalOpacity);
                for (std::size_t charIndex = 0;
                     charIndex < line->chars.size();
                     ++charIndex) {
                    const Impl::CachedChar &ch = line->chars[charIndex];
                    if (ch.styleIndex != styleIndex) {
                        continue;
                    }
                    const bool grouped = charUsesGroupedGlowAt(charIndex);
                    const N3WipePhase phase = wipePhaseAt(line->chars, charIndex);
                    mixValue(charIndex);
                    mixValue(grouped ? 1u : 0u);
                    if (!grouped) {
                        continue;
                    }
                    mixValue(static_cast<std::uint64_t>(phase));
                    if (phase == N3WipePhase::Wiping) {
                        cacheable = false;
                        break;
                    }
                    // 编组源的几何是逐帧动画后的（utopia 入场过冲 / 整字放大
                    // 缩放等），而缓存签名里没有变换矩阵：正在缩放的字若命中
                    // 上一帧的光晕位图，光晕会冻结在峰值大小（文字缩回、发光
                    // 不缩）。含变换字符的帧跳过跨帧缓存，等缩放落定再缓存。
                    if (charTransformedAt(charIndex)) {
                        cacheable = false;
                        break;
                    }
                    mixFloat(characterOpacityAt(charIndex));
                }
            }
            const int cachePasses = std::clamp(
                charStyle.glowConcentrationForState(after), 0, 2
            ) + 1;
            const bool cacheHitEnabled = impl_->glowBlurCacheMode == 4
                ? true
                : impl_->glowBlurCacheMode != 2;
            if (cacheable && cacheHitEnabled
                && impl_->glowBlurCacheMode != 4) {
                for (Impl::GlowBlurCacheEntry &entry : impl_->glowBlurCache) {
                    if (entry.line == line
                        && entry.styleIndex == styleIndex
                        && entry.after == after
                        && entry.contentSignature == signature
                        && entry.radius == radius
                        && entry.passes == cachePasses
                        && entry.blurred != nullptr) {
                        entry.lastUsed = ++impl_->glowBlurCacheSerial;
                        ++impl_->glowBlurCacheHits;
                        layer.cachedOwned = entry.blurred;
                        layer.sourceRect = entry.sourceRect;
                        inlineGlowLayers.push_back(std::move(layer));
                        return;
                    }
                }
            }
            if ((spinDirection != 0 || dripDirection != 0 || useUtopiaTransition)
                && charOnly >= 0) {
                const CharacterAnimationState animationState = characterAnimationAt(
                    static_cast<std::size_t>(charOnly)
                );
                layer.transform = D2D1::Matrix3x2F::Translation(-dx, -dy)
                    * animationState.matrix
                    * D2D1::Matrix3x2F::Translation(dx, dy);
                layer.hasTransform = animationState.transformed;
            }
            Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrush(
                after ? charStyle.afterDecorPaint : charStyle.beforeDecorPaint,
                mainPaintBounds(
                    after ? charStyle.afterDecorPaint : charStyle.beforeDecorPaint,
                    styleIndex
                ),
                after ? charStyle.afterDecor : charStyle.beforeDecor
            );
            const float sourceWidth = std::max(charStyle.strokeWidth, 0.0f)
                + std::max(charStyle.stroke2Width, 0.0f)
                + static_cast<float>(radius);
            const float pad = sourceWidth * 0.5f + radius * 3.0f + 2.0f;
            bool hasContent = !impl_->glowDirtyRectEnabled;
            D2D1_RECT_F content = unionRect(line->bounds, line->fillBounds);
            if (impl_->glowDirtyRectEnabled) {
                for (std::size_t charIndex = 0;
                     charIndex < line->chars.size(); ++charIndex) {
                    const Impl::CachedChar &ch = line->chars[charIndex];
                    if ((charOnly >= 0
                            && static_cast<int>(charIndex) != charOnly)
                        || ch.styleIndex != styleIndex
                        || characterOpacityAt(charIndex) <= 0.0f) {
                        continue;
                    }
                    bool visible = false;
                    if (charOnly >= 0) {
                        if (ch.geometry != nullptr) {
                            const N3WipePhase phase = wipePhaseAt(
                                line->chars, charIndex
                            );
                            visible = after
                                ? phase != N3WipePhase::Before
                                : phase != N3WipePhase::After;
                        }
                    } else if (charUsesGroupedGlowAt(charIndex)
                               && charGeometryAt(charIndex) != nullptr) {
                        const N3WipePhase phase = wipePhaseAt(
                            line->chars, charIndex
                        );
                        visible = after
                            ? phase != N3WipePhase::Before
                            : phase != N3WipePhase::After;
                    }
                    if (!visible) {
                        continue;
                    }
                    const D2D1_RECT_F charBounds = D2D1::RectF(
                        ch.left, ch.top, ch.right, ch.bottom
                    );
                    content = hasContent
                        ? unionRect(content, charBounds)
                        : charBounds;
                    hasContent = true;
                }
            }
            if (!hasContent) {
                return;
            }
            // 行内混合样式行的逐字编组发光：整字放大同样绕字心放大，外扩。
            content = zoomPulseGlowContent(content);
            layer.sourceRect = glowOutputRect(
                content, sourceWidth, radius
            );
            count(
                frameDiagnostics.glowSourceAreaPx,
                rectAreaPx(layer.sourceRect)
            );
            const D2D1_RECT_F clearRect = glowClearBounds(
                layer.sourceRect, radius
            );
            layer.source = acquireGlowScratch(
                clearRect.right - clearRect.left,
                clearRect.bottom - clearRect.top
            );
            layer.blur = acquireGlowEffect();
            layer.effectRect = impl_->glowDirtyRectEnabled
                ? D2D1::RectF(
                    layer.sourceRect.left - clearRect.left,
                    layer.sourceRect.top - clearRect.top,
                    layer.sourceRect.right - clearRect.left,
                    layer.sourceRect.bottom - clearRect.top
                )
                : D2D1::RectF(
                    layer.sourceRect.left + dx,
                    layer.sourceRect.top + dy,
                    layer.sourceRect.right + dx,
                    layer.sourceRect.bottom + dy
                );
            context->SetTarget(layer.source);
            context->SetTransform(
                impl_->glowDirtyRectEnabled
                    ? D2D1::Matrix3x2F::Translation(
                        -clearRect.left, -clearRect.top
                    )
                    : D2D1::Matrix3x2F::Translation(dx, dy)
            );
            context->BeginDraw();
            context->Clear(D2D1::ColorF(0.0f, 0.0f));
            pushAxisAlignedClip(
                clearRect, D2D1_ANTIALIAS_MODE_ALIASED
            );
            for (std::size_t charIndex = 0; charIndex < line->chars.size(); ++charIndex) {
                const Impl::CachedChar &ch = line->chars[charIndex];
                if ((charOnly >= 0 && static_cast<int>(charIndex) != charOnly)
                    || ch.styleIndex != styleIndex) {
                    continue;
                }
                if (charOnly >= 0) {
                    // Per-character layer: draw the upright cached glyph and
                    // apply the animation matrix to the blurred result.
                    const N3WipePhase phase = wipePhaseAt(line->chars, charIndex);
                    if (ch.geometry == nullptr
                        || (phase == N3WipePhase::Before && after)
                        || (phase == N3WipePhase::After && !after)) {
                        continue;
                    }
                    brush->SetOpacity(
                        globalOpacity * characterOpacityAt(charIndex)
                    );
                    D2D1_RECT_F clip{};
                    bool needClip = false;
                    if (phase == N3WipePhase::Wiping) {
                        // Clip by this character's phase, not the line-wide
                        // front: before the first character starts that front
                        // rests at line->bounds.left (bare ink union), which
                        // sits right of the first glyph's wipe-left and glow
                        // stroke ring, so clipping a Before-phase glyph there
                        // cuts the left half of its before-glow.
                        if (useUtopiaTransition) {
                            const auto [animatedBounds, animatedEdge] =
                                utopiaCharWipe(charIndex);
                            clip = directionalWipeClip(
                                animatedBounds, animatedEdge, pad, after
                            );
                        } else {
                            clip = directionalWipeClip(
                                line->bounds,
                                delegatedWipeCoordinateAt(line->chars, charIndex),
                                pad,
                                after
                            );
                        }
                        needClip = true;
                    }
                    if (needClip) {
                        pushAxisAlignedClip(
                            clip, D2D1_ANTIALIAS_MODE_ALIASED
                        );
                    }
                    context->DrawGeometry(
                        ch.geometry.Get(), brush.Get(), sourceWidth
                    );
                    if (needClip) {
                        context->PopAxisAlignedClip();
                    }
                    continue;
                }
                if (!charUsesGroupedGlowAt(charIndex)) {
                    continue;
                }
                ID2D1Geometry *geometry = charGeometryAt(charIndex);
                if (geometry == nullptr) {
                    continue;
                }
                const N3WipePhase phase = wipePhaseAt(line->chars, charIndex);
                if ((phase == N3WipePhase::Before && after)
                    || (phase == N3WipePhase::After && !after)) {
                    continue;
                }
                // Same phase-based rule as the per-character branch and the
                // grouped main path's pushGlowClip: only a Wiping glyph splits
                // its glow source at the (delegated) front; Before/After-phase
                // glyphs keep their full halo.
                const bool needClip = phase == N3WipePhase::Wiping;
                brush->SetOpacity(
                    globalOpacity * characterOpacityAt(charIndex)
                );
                if (needClip) {
                    D2D1_RECT_F clip{};
                    if (useUtopiaTransition) {
                        const auto [animatedBounds, animatedEdge] =
                            utopiaCharWipe(charIndex);
                        clip = directionalWipeClip(
                            animatedBounds, animatedEdge, pad, after
                        );
                    } else {
                        clip = directionalWipeClip(
                            line->bounds,
                            delegatedWipeCoordinateAt(line->chars, charIndex),
                            pad,
                            after
                        );
                    }
                    pushAxisAlignedClip(
                        clip, D2D1_ANTIALIAS_MODE_ALIASED
                    );
                }
                context->DrawGeometry(geometry, brush.Get(), sourceWidth);
                if (needClip) {
                    context->PopAxisAlignedClip();
                }
            }
            context->PopAxisAlignedClip();
            endDrawMeasured(
                "ID2D1DeviceContext::EndDraw(inline glow source)",
                frameDiagnostics.endDrawInlineGlowSourceMs,
                frameDiagnostics.endDrawInlineGlowSourceCount
            );
            layer.blur->SetInput(0, layer.source);
            const int passes = std::clamp(
                charStyle.glowConcentrationForState(after), 0, 2
            ) + 1;
            for (int index = 0; index < passes; ++index) {
                layer.sigmas.push_back(radius - index * radius / passes);
            }
            if (cacheable && impl_->glowBlurCacheMode != 3) {
                // 烘焙：把多 pass blur 展平进 sourceRect 尺寸的缓存位图，
                // 烘焙帧与命中帧统一走 DrawBitmap（见下方 cachedOwned 赋值）。
                // 若烘焙帧走逐 pass DrawImage 而命中帧走 DrawBitmap，两条
                // 路径在 clearRect 裁剪边界有 1-3 单位光晕尾差；多 worker
                // 预览各持一份缓存、各自在不同帧发生 miss→hit 翻转，翻转
                // 帧在相邻帧键出自不同 worker 时显形为装饰抖动。单一合成
                // 路径后缓存冷热不再影响任何一帧的画面。
                const float rectW = layer.sourceRect.right - layer.sourceRect.left;
                const float rectH = layer.sourceRect.bottom - layer.sourceRect.top;
                if (rectW >= 1.0f && rectH >= 1.0f
                    && rectW <= 8192.0f && rectH <= 8192.0f) {
                    Microsoft::WRL::ComPtr<ID2D1Bitmap1> cacheBitmap;
                    if (SUCCEEDED(context->CreateBitmap(
                            D2D1::SizeU(
                                static_cast<UINT32>(std::ceil(rectW)),
                                static_cast<UINT32>(std::ceil(rectH))
                            ),
                            nullptr,
                            0,
                            &bitmapProperties,
                            cacheBitmap.ReleaseAndGetAddressOf()
                        ))) {
                        Microsoft::WRL::ComPtr<ID2D1Image> previousTarget;
                        context->GetTarget(&previousTarget);
                        D2D1_MATRIX_3X2_F previousTransform{};
                        context->GetTransform(&previousTransform);
                        context->SetTarget(cacheBitmap.Get());
                        context->SetTransform(D2D1::Matrix3x2F::Identity());
                        context->BeginDraw();
                        context->Clear(D2D1::ColorF(0.0f, 0.0f));
                        for (int sigma : layer.sigmas) {
                            checkHr(
                                layer.blur->SetValue(
                                    D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION,
                                    static_cast<float>(sigma)
                                ),
                                "ID2D1Effect::SetValue(glow cache StandardDeviation)",
                                device_
                            );
                            context->DrawImage(
                                layer.blur,
                                D2D1::Point2F(0.0f, 0.0f),
                                layer.effectRect
                            );
                        }
                        checkHr(
                            context->EndDraw(),
                            "ID2D1DeviceContext::EndDraw(glow cache bake)",
                            device_
                        );
                        context->SetTarget(previousTarget.Get());
                        context->SetTransform(previousTransform);
                        Impl::GlowBlurCacheEntry entry;
                        entry.line = line;
                        entry.styleIndex = styleIndex;
                        entry.after = after;
                        entry.contentSignature = signature;
                        entry.radius = radius;
                        entry.passes = passes;
                        entry.sourceRect = layer.sourceRect;
                        entry.blurred = std::move(cacheBitmap);
                        entry.lastUsed = ++impl_->glowBlurCacheSerial;
                        // 现烘现用：烘焙帧也画展平位图（与命中帧同一像素
                        // 路径，见上）。正常模式与诊断 mode 4 的差别只在
                        // 是否跨帧存储。
                        layer.cachedOwned = entry.blurred;
                        if (impl_->glowBlurCacheMode == 4) {
                            // 诊断 mode 4：不跨帧取缓存，每帧现烘现用——
                            // 用于隔离“跨帧过期”变量。
                        } else if (impl_->glowBlurCache.size()
                            >= Impl::glowBlurCacheCapacity) {
                            auto victim = std::min_element(
                                impl_->glowBlurCache.begin(),
                                impl_->glowBlurCache.end(),
                                [](const Impl::GlowBlurCacheEntry &a,
                                   const Impl::GlowBlurCacheEntry &b) {
                                    return a.lastUsed < b.lastUsed;
                                }
                            );
                            *victim = std::move(entry);
                        } else {
                            impl_->glowBlurCache.push_back(std::move(entry));
                        }
                    }
                }
            }
            inlineGlowLayers.push_back(std::move(layer));
        };
        if (line->hasInlineStyles) {
            std::vector<int> styleIndices;
            for (const Impl::CachedChar &ch : line->chars) {
                if (std::find(styleIndices.begin(), styleIndices.end(), ch.styleIndex)
                    == styleIndices.end()) {
                    styleIndices.push_back(ch.styleIndex);
                }
            }
            for (int styleIndex : styleIndices) {
                appendInlineGlowLayer(styleIndex, false, -1);
                appendInlineGlowLayer(styleIndex, true, -1);
            }
        }
        if (spinDirection != 0 || dripDirection != 0 || useUtopiaTransition) {
            for (std::size_t charIndex = 0; charIndex < line->chars.size(); ++charIndex) {
                if (!charTransformedAt(charIndex)
                    || charUsesGroupedGlowAt(charIndex)) {
                    continue;
                }
                const int styleIndex = line->chars[charIndex].styleIndex;
                appendInlineGlowLayer(styleIndex, false, static_cast<int>(charIndex));
                appendInlineGlowLayer(styleIndex, true, static_cast<int>(charIndex));
            }
        }

        // Karaoke scan-line (front sweep) highlight. Legacy glow-layer plumbing
        // remains below for structural locality, but scanlineRadius is fixed to
        // zero: current rendering uses inner feather slices only.
        struct ScanlineGlowLayer {
            ID2D1Bitmap1 *source = nullptr;
            ID2D1Effect *blur = nullptr;
            std::vector<int> sigmas;
            D2D1_RECT_F sourceRect{};
            D2D1_RECT_F effectRect{};
        };
        const bool scanlineActive = line->scanlineEnabled
            && !noWipe
            && !mainWipeComplete
            && hasAfterWipe;
        // 底色发光保留 before/after 两侧各自的色相和饱和度，只提高 HSV
        // 的 V；单独颜色模式仍使用用户指定的统一颜色；跟随字体两档与
        // 底色发光同一通路（当前行实际配色、全层重绘、共用提亮），但整
        // 条带固定用走字前/走字后那一态；角色配色模式整条带用
        // scanlineRolePaint（来源的「走字后-主文字」填充）且只重绘字形
        // 填充层（描边层跳过，与 Painter 的 role 分支同口径）。
        const bool scanlineBrighten = style.scanlineMode == "brighten";
        const bool scanlineFollowBefore = style.scanlineMode == "follow_before";
        const bool scanlineFollowAfter = style.scanlineMode == "follow_after";
        const bool scanlineFollows = scanlineFollowBefore || scanlineFollowAfter;
        const bool scanlineRole = style.scanlineMode == "role";
        float scanlineAlpha = scanlineBrighten
            ? (style.scanlineBrightness > 0.0f ? 1.0f : 0.0f)
            : 1.0f;
        if (style.scanlineShape != "band"
            && !line->displayWindows.empty()) {
            const DisplayWindow &window = line->displayWindows.front();
            int lastCharEnd = line->endMs;
            for (const auto &ch : line->chars) {
                lastCharEnd = std::max(lastCharEnd, ch.endMs);
            }
            const auto smooth = [](float value) {
                const float progress = std::clamp(value, 0.0f, 1.0f);
                return progress * progress * (3.0f - 2.0f * progress);
            };
            const float fadeIn = smooth(
                (static_cast<float>(tMs) - window.startMs) / 160.0f
            );
            const int fadeOutStart = std::max(lastCharEnd, window.endMs - 220);
            float fadeOut = 1.0f;
            if (fadeOutStart < window.endMs && tMs > fadeOutStart) {
                fadeOut = smooth(
                    (window.endMs - static_cast<float>(tMs))
                        / static_cast<float>(
                            std::max(window.endMs - fadeOutStart, 1)
                        )
                );
            }
            scanlineAlpha *= std::min(fadeIn, fadeOut);
        }
        // 自定义图片形态关闭「文字高亮」时不再画普通高亮带（主文字/角色
        // 行/注音三处共用本闸门）；素材未成功解码时恒回退绘制普通高亮带
        // ——镜像 Painter scanline.ScanlineParams.suppress_strip 的口径。
        const bool scanlineStripSuppressed = style.scanlineShape == "image"
            && !style.scanlineImageBandEnabled
            && impl_->scanlineImage.valid;
        const RgbaColor scanlineColorValue = style.scanlineColor;
        const float scanlineBrightness = std::clamp(
            style.scanlineBrightness, 0.0f, 1.0f
        );
        const float scanlineHalfWidth = std::max(style.scanlineWidth, 1.0f) * 0.5f;
        const auto rectsOverlap = [](const D2D1_RECT_F &a, const D2D1_RECT_F &b) {
            return a.left < b.right && b.left < a.right
                && a.top < b.bottom && b.top < a.bottom;
        };
        const auto scanlineBandRect = [&](const D2D1_RECT_F &bounds, float edge) {
            return style.vertical
                ? D2D1::RectF(
                    bounds.left, edge - scanlineHalfWidth,
                    bounds.right, edge + scanlineHalfWidth
                )
                : D2D1::RectF(
                    edge - scanlineHalfWidth, fullWipeClipTop,
                    edge + scanlineHalfWidth, fullWipeClipBottom
                );
        };
        const auto scanlineFeatherSlices = [&](float edge) {
            std::vector<std::pair<D2D1_RECT_F, float>> slices;
            const float softness = std::min(
                std::max(style.scanlineGlowRadius, 0.0f), scanlineHalfWidth
            );
            const float core = scanlineHalfWidth - softness;
            const int count = std::clamp(
                static_cast<int>(std::lround(scanlineHalfWidth * 2.0f)), 1, 64
            );
            const float step = scanlineHalfWidth * 2.0f / static_cast<float>(count);
            slices.reserve(static_cast<std::size_t>(count));
            for (int index = 0; index < count; ++index) {
                const float offset = -scanlineHalfWidth
                    + static_cast<float>(index) * step;
                const float distance = std::abs(offset + step * 0.5f);
                float alpha = 1.0f;
                if (softness > 0.0f && distance > core) {
                    const float progress = std::clamp(
                        (scanlineHalfWidth - distance) / softness, 0.0f, 1.0f
                    );
                    alpha = progress * progress * (3.0f - 2.0f * progress);
                }
                if (alpha <= 0.0f) {
                    continue;
                }
                const D2D1_RECT_F rect = style.vertical
                    ? D2D1::RectF(
                        line->bounds.left, edge + offset,
                        line->bounds.right, edge + offset + step
                    )
                    : D2D1::RectF(
                        edge + offset, fullWipeClipTop,
                        edge + offset + step, fullWipeClipBottom
                    );
                slices.emplace_back(rect, alpha);
            }
            return slices;
        };
        // One band target per character: utopia follows the transformed wipe
        // edge of the wiping glyph, the plain wipe uses the shared line front.
        //  Returns nullopt when the char carries no band this frame: bitmap
        // guides are skipped like the body path, and only a character whose
        // own wipe window contains tMs (closed, so the hand-off arrival frame
        // keeps its band) carries it — a front resting inside a timing gap
        // must not park the highlight on the next (unsung) character's rim.
        // This matches the Painter's ``main_scanline_front`` and the per-unit
        // ruby fragment gate.
        const auto scanlineCharBand = [&](std::size_t charIndex)
            -> std::optional<std::pair<D2D1_RECT_F, float>> {
            const Impl::CachedChar &ch = line->chars[charIndex];
            if (ch.bitmapGuide.has_value()) {
                return std::nullopt;
            }
            const int start = wipeStartMs(ch);
            const int end = wipeEndMs(ch);
            if (!(start != end && start <= tMs && tMs <= end)) {
                return std::nullopt;
            }
            if (useUtopiaTransition) {
                const auto animated = utopiaCharWipe(charIndex);
                return std::make_pair(
                    scanlineBandRect(animated.first, animated.second),
                    animated.second
                );
            }
            return std::make_pair(
                scanlineBandRect(
                    D2D1::RectF(ch.left, ch.top, ch.right, ch.bottom), wipeEdge
                ),
                wipeEdge
            );
        };
        const auto scanlinePaintFor = [&](const PaintStyle &source) {
            if (scanlineRole) {
                return style.scanlineRolePaint;
            }
            return (scanlineBrighten || scanlineFollows)
                ? brightenPaintHsvValue(source, scanlineBrightness)
                : solidPaint(scanlineColorValue);
        };
        const auto scanlineColorFor = [&](const RgbaColor &source) {
            if (scanlineRole) {
                return style.scanlineRolePaint.color;
            }
            return (scanlineBrighten || scanlineFollows)
                ? brightenHsvValue(source, scanlineBrightness)
                : scanlineColorValue;
        };
        // Continuous feather for the scan-line band: a per-pixel smoothstep
        // mask rasterised once with an ordered 4x4 dither. A gradient-brush
        // mask quantises to 8 bits in hardware; on gentle falloff slopes the
        // plateaus show up as vertical banding. Dithering breaks the plateaus
        // into high-frequency texture the eye ignores. One small bitmap per
        // line per frame (band size, ~tens of microseconds) keeps the cost
        // negligible, and a 1:1 bitmap-brush alignment avoids any filtering.
        const auto scanlineMaskBrush = [&](
            const D2D1_RECT_F &maskRect, float edge
        ) -> Microsoft::WRL::ComPtr<ID2D1BitmapBrush> {
            // Recursively built 16x16 Bayer table (values 0..255), generated
            // once per process: pattern periodicity 16 px stays below the
            // eye's structure threshold on the gentlest falloff slopes.
            struct Bayer16 {
                float values[16][16];
                Bayer16() {
                    float m[256] = {0.0f};
                    const float base[2][2] = {{0.0f, 2.0f}, {3.0f, 1.0f}};
                    int n = 1;
                    while (n < 16) {
                        float next[32][32];
                        for (int i = 0; i < n; ++i) {
                            for (int j = 0; j < n; ++j) {
                                next[2 * i][2 * j] = 4 * m[i * n + j] + base[0][0];
                                next[2 * i][2 * j + 1] = 4 * m[i * n + j] + base[0][1];
                                next[2 * i + 1][2 * j] = 4 * m[i * n + j] + base[1][0];
                                next[2 * i + 1][2 * j + 1] = 4 * m[i * n + j] + base[1][1];
                            }
                        }
                        n *= 2;
                        for (int i = 0; i < n; ++i) {
                            for (int j = 0; j < n; ++j) {
                                m[i * n + j] = next[i][j];
                            }
                        }
                    }
                    for (int i = 0; i < 16; ++i) {
                        for (int j = 0; j < 16; ++j) {
                            values[i][j] = m[i * 16 + j] / 256.0f - 0.5f;
                        }
                    }
                }
            };
            static const Bayer16 kBayer;
            const float softness = std::min(
                std::max(style.scanlineGlowRadius, 0.0f), scanlineHalfWidth
            );
            const float core = scanlineHalfWidth - softness;
            const UINT32 maskWidth = static_cast<UINT32>(
                std::max(std::ceil(maskRect.right - maskRect.left), 1.0f)
            );
            const UINT32 maskHeight = static_cast<UINT32>(
                std::max(std::ceil(maskRect.bottom - maskRect.top), 1.0f)
            );
            std::vector<std::uint8_t> pixels(
                static_cast<std::size_t>(maskWidth) * maskHeight * 4, 0
            );
            for (UINT32 y = 0; y < maskHeight; ++y) {
                for (UINT32 x = 0; x < maskWidth; ++x) {
                    const float distance = std::abs(
                        static_cast<float>(x) + 0.5f
                        + maskRect.left - edge
                    );
                    float strength = 1.0f;
                    if (softness > 0.0f && distance > core) {
                        const float progress = std::clamp(
                            (scanlineHalfWidth - distance) / softness, 0.0f, 1.0f
                        );
                        strength = progress * progress * (3.0f - 2.0f * progress);
                    }
                    const float dithered = strength
                        + (kBayer.values[y & 15][x & 15]) / 255.0f;
                    const auto value = static_cast<std::uint8_t>(std::clamp(
                        std::lround(dithered * 255.0f), 0L, 255L
                    ));
                    std::uint8_t *px = &pixels[
                        (static_cast<std::size_t>(y) * maskWidth + x) * 4
                    ];
                    px[0] = value;
                    px[1] = value;
                    px[2] = value;
                    px[3] = value;
                }
            }
            // D2D 资源构造(位图上传 + 画刷包装)走 paint_resources 封装;
            // Bayer 抖动距离场的像素生成是纯计算,留在渲染侧。
            return createScanlineMaskBrush(
                context, pixels.data(), maskWidth, maskHeight,
                maskRect.left, maskRect.top, device_
            );
        };
        const auto pushScanlineStateClipMode = [&](
            float edge, bool after, D2D1_ANTIALIAS_MODE antialiasMode
        ) {
            pushAxisAlignedClip(
                directionalWipeClip(line->bounds, edge, geometryPad, after),
                antialiasMode
            );
        };
        const auto pushScanlineStateClip = [&](float edge, bool after) {
            pushScanlineStateClipMode(
                edge, after, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
            );
        };
        ScanlineGlowLayer scanlineMainGlow;
        ScanlineGlowLayer scanlineRubyGlow;
        // Scan-line softness is an opacity falloff strictly inside glyph
        // geometry.  Do not build the ordinary outward glow source: it leaks
        // into transparent counters and gaps between neighbouring glyphs.
        const int scanlineRadius = 0;
        auto prepareScanlineGlowLayer = [&](ScanlineGlowLayer &layer,
                                            const D2D1_RECT_F &content,
                                            float stroke, float stroke2,
                                            auto &&drawSource) {
            const float sourceWidth = std::max(stroke, 0.0f)
                + std::max(stroke2, 0.0f)
                + static_cast<float>(scanlineRadius);
            layer.sourceRect = glowOutputRect(content, sourceWidth, scanlineRadius);
            count(
                frameDiagnostics.glowSourceAreaPx,
                rectAreaPx(layer.sourceRect)
            );
            const D2D1_RECT_F clearRect = glowClearBounds(
                layer.sourceRect, scanlineRadius
            );
            layer.source = acquireGlowScratch(
                clearRect.right - clearRect.left,
                clearRect.bottom - clearRect.top
            );
            layer.blur = acquireGlowEffect();
            layer.effectRect = impl_->glowDirtyRectEnabled
                ? D2D1::RectF(
                    layer.sourceRect.left - clearRect.left,
                    layer.sourceRect.top - clearRect.top,
                    layer.sourceRect.right - clearRect.left,
                    layer.sourceRect.bottom - clearRect.top
                )
                : D2D1::RectF(
                    layer.sourceRect.left + dx,
                    layer.sourceRect.top + dy,
                    layer.sourceRect.right + dx,
                    layer.sourceRect.bottom + dy
                );
            context->SetTarget(layer.source);
            context->SetTransform(
                impl_->glowDirtyRectEnabled
                    ? D2D1::Matrix3x2F::Translation(
                        -clearRect.left, -clearRect.top
                    )
                    : D2D1::Matrix3x2F::Translation(dx, dy)
            );
            context->BeginDraw();
            context->Clear(D2D1::ColorF(0.0f, 0.0f));
            pushAxisAlignedClip(clearRect, D2D1_ANTIALIAS_MODE_ALIASED);
            drawSource();
            context->PopAxisAlignedClip();
            endDrawMeasured(
                "ID2D1DeviceContext::EndDraw(scanline glow source)",
                frameDiagnostics.endDrawInlineGlowSourceMs,
                frameDiagnostics.endDrawInlineGlowSourceCount
            );
            layer.blur->SetInput(0, layer.source);
            layer.sigmas.push_back(scanlineRadius);
        };
        auto drawScanlineGlowLayer = [&](ScanlineGlowLayer &layer) {
            context->SetTransform(lineViewportTransform);
            const D2D1_RECT_F imageRect = D2D1::RectF(
                layer.sourceRect.left + dx, layer.sourceRect.top + dy,
                layer.sourceRect.right + dx, layer.sourceRect.bottom + dy
            );
            for (int sigma : layer.sigmas) {
                checkHr(
                    layer.blur->SetValue(
                        D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION,
                        static_cast<float>(sigma)
                    ),
                    "ID2D1Effect::SetValue(scanline StandardDeviation)",
                    device_
                );
                context->DrawImage(
                    layer.blur,
                    D2D1::Point2F(imageRect.left, imageRect.top),
                    layer.effectRect
                );
            }
        };
        if (scanlineActive && !scanlineStripSuppressed && scanlineRadius > 0 && scanlineAlpha > 0.0f) {
            const float mainGlowStroke = std::max(style.strokeWidth, 0.0f)
                + std::max(style.stroke2Width, 0.0f)
                + static_cast<float>(scanlineRadius);
            const auto charContentRect = [&](std::size_t charIndex) {
                const Impl::CachedChar &ch = line->chars[charIndex];
                return expandedRect(
                    D2D1::RectF(ch.left, ch.top, ch.right, ch.bottom),
                    mainGlowStroke
                );
            };
            bool hasMainContent = false;
            D2D1_RECT_F mainContent{};
            for (std::size_t charIndex = 0; charIndex < line->chars.size(); ++charIndex) {
                const auto band = scanlineCharBand(charIndex);
                if (!band.has_value()) {
                    continue;
                }
                const D2D1_RECT_F content = charContentRect(charIndex);
                if (!rectsOverlap(band->first, content)) {
                    continue;
                }
                mainContent = hasMainContent
                    ? unionRect(mainContent, content)
                    : content;
                hasMainContent = true;
            }
            if (hasMainContent) {
                prepareScanlineGlowLayer(
                    scanlineMainGlow, mainContent,
                    style.strokeWidth, style.stroke2Width,
                    [&]() {
                        for (std::size_t charIndex = 0;
                             charIndex < line->chars.size(); ++charIndex) {
                            const auto band = scanlineCharBand(charIndex);
                            ID2D1Geometry *geometry = charGeometryAt(charIndex);
                            if (!band.has_value() || geometry == nullptr) {
                                continue;
                            }
                            const Impl::CachedChar &ch = line->chars[charIndex];
                            const TextStyle &charStyle = ch.styleIndex >= 0
                                && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                                ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                                : style;
                            for (bool after : {false, true}) {
                                const PaintStyle sourcePaint = after
                                    ? charStyle.afterFillPaint
                                    : charStyle.beforeFillPaint;
                                const RgbaColor sourceColor = after
                                    ? charStyle.afterFill
                                    : charStyle.beforeFill;
                                const PaintStyle paint = scanlinePaintFor(sourcePaint);
                                const RgbaColor color = scanlineColorFor(sourceColor);
                                Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrush(
                                    paint, mainPaintBounds(paint, ch.styleIndex), color
                                );
                                brush->SetOpacity(
                                    globalOpacity * characterOpacityAt(charIndex)
                                        * scanlineAlpha
                                );
                                pushAxisAlignedClip(
                                    band->first, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                                );
                                pushScanlineStateClip(band->second, after);
                                context->DrawGeometry(
                                    geometry, brush.Get(), mainGlowStroke
                                );
                                context->PopAxisAlignedClip();
                                context->PopAxisAlignedClip();
                            }
                        }
                    }
                );
            }
            bool hasRubyContent = false;
            D2D1_RECT_F rubyContent{};
            for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
                const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
                if (useUtopiaTransition) {
                    for (std::size_t unitIndex = 0;
                         unitIndex < ruby.geometries.size(); ++unitIndex) {
                        if (rubyUnitWipePhaseAt(ruby, unitIndex)
                            != N3WipePhase::Wiping) {
                            continue;
                        }
                        const auto animated = utopiaRubyUnitWipe(
                            ruby, rubyIndex, unitIndex, rubyStyleFor(ruby.styleIndex)
                        );
                        rubyContent = hasRubyContent
                            ? unionRect(rubyContent, animated.first)
                            : animated.first;
                        hasRubyContent = true;
                    }
                } else if (rubyWipePhaseAt(ruby) == N3WipePhase::Wiping) {
                    rubyContent = hasRubyContent
                        ? unionRect(rubyContent, ruby.bounds)
                        : ruby.bounds;
                    hasRubyContent = true;
                }
            }
            if (hasRubyContent) {
                prepareScanlineGlowLayer(
                    scanlineRubyGlow, rubyContent,
                    style.rubyStrokeWidth, style.rubyStroke2Width,
                    [&]() {
                        for (std::size_t rubyIndex = 0;
                             rubyIndex < line->rubies.size(); ++rubyIndex) {
                            const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
                            const TextStyle &rubyStyle = rubyStyleFor(
                                ruby.styleIndex
                            );
                            const float rubyGlowStroke = std::max(
                                rubyStyle.rubyStrokeWidth, 0.0f
                            ) + std::max(rubyStyle.rubyStroke2Width, 0.0f)
                                + static_cast<float>(scanlineRadius);
                            for (std::size_t unitIndex = 0;
                                 unitIndex < ruby.geometries.size(); ++unitIndex) {
                                ID2D1Geometry *geometry = rubyGeometryAt(
                                    rubyIndex, unitIndex
                                );
                                D2D1_RECT_F band{};
                                if (geometry == nullptr) {
                                    continue;
                                }
                                if (useUtopiaTransition) {
                                    if (rubyUnitWipePhaseAt(ruby, unitIndex)
                                        != N3WipePhase::Wiping) {
                                        continue;
                                    }
                                    const auto animated = utopiaRubyUnitWipe(
                                        ruby, rubyIndex, unitIndex, rubyStyle
                                    );
                                    band = scanlineBandRect(
                                        animated.first, animated.second
                                    );
                                } else {
                                    if (rubyWipePhaseAt(ruby)
                                        != N3WipePhase::Wiping) {
                                        continue;
                                    }
                                    band = scanlineBandRect(
                                        ruby.bounds, rubyWipeEdgeAt(ruby)
                                    );
                                }
                                const float edge = style.vertical
                                    ? (band.top + band.bottom) * 0.5f
                                    : (band.left + band.right) * 0.5f;
                                for (bool after : {false, true}) {
                                    const PaintStyle sourcePaint = after
                                        ? rubyStyle.rubyAfterFillPaint
                                        : rubyStyle.rubyBeforeFillPaint;
                                    const RgbaColor sourceColor = after
                                        ? rubyStyle.rubyAfterFill
                                        : rubyStyle.rubyBeforeFill;
                                    const PaintStyle paint = scanlinePaintFor(sourcePaint);
                                    const RgbaColor color = scanlineColorFor(sourceColor);
                                    Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrush(
                                        paint, rubyPaintBounds(
                                            paint, ruby.fillBounds,
                                            ruby.horizontalFillBounds
                                        ), color
                                    );
                                    brush->SetOpacity(
                                        globalOpacity
                                            * rubyUnitOpacityAt(ruby, unitIndex)
                                            * scanlineAlpha
                                    );
                                    pushAxisAlignedClip(
                                        band, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                                    );
                                    pushScanlineStateClip(edge, after);
                                    context->DrawGeometry(
                                        geometry, brush.Get(), rubyGlowStroke
                                    );
                                    context->PopAxisAlignedClip();
                                    context->PopAxisAlignedClip();
                                }
                            }
                        }
                    }
                );
            }
        }
        frameDiagnostics.glowMs += elapsedMs(glowStart);

        // auto 档柱体发光源：每柱一枚（镜像 Painter 逐柱 paint_glow_path，
        // 覆盖/未覆盖柱各自的半径与配色）。柱动画不在源里，合成时套在
        // 模糊结果上（blur-then-transform）。源笔宽 = 描边(+二重)+半径，
        // padding 与 Painter glow_extent 同式（笔宽/2 + 3R + 2）。
        if (volumeAutoDecorated
            && signalState.visible
            && (barDecor.decorationKindForState(false) == "glow"
                || barDecor.decorationKindForState(true) == "glow")
            && signalState.opacity > 0.0f
            && style.volumeOpacity > 0.0f) {
            const float groupOpacityBase = std::clamp(
                style.volumeOpacity * flashBrushAlpha * lineAnimationOpacity,
                0.0f,
                1.0f
            );
            const float glowBase
                = volumeDecorStroke2Width > 0.0f
                ? volumeDecorStrokeWidth + volumeDecorStroke2Width
                : volumeDecorStrokeWidth;
            for (int index = 0; index < signalGeometry.count; ++index) {
                const bool covered = index <= signalState.activeIndex;
                if (barDecor.decorationKindForState(covered) != "glow"
                    || barDecor.glowConcentrationForState(covered) < 0) {
                    continue;
                }
                const int radius = static_cast<int>(std::lround(
                    std::max(
                        0.0f,
                        (covered
                            ? barDecor.glowAfterRadius
                            : barDecor.glowBeforeRadius)
                            * volumeDecorScale
                    )
                ));
                if (radius <= 0) {
                    continue;
                }
                const BarAnimationState animation = barAnimationAt(
                    index, 0.0f, 0.0f
                );
                if (animation.opacity <= 0.0f) {
                    continue;
                }
                const float glowPen = std::max(
                    1.0f, glowBase + static_cast<float>(radius)
                );
                const float pad = std::ceil(
                    glowPen / 2.0f + static_cast<float>(radius) * 3.0f
                ) + 2.0f;
                const D2D1_RECT_F barRect = volumeBarRectAt(index);
                VolumeBarGlowLayer layer;
                layer.layerRect = D2D1::RectF(
                    barRect.left - pad,
                    barRect.top - pad,
                    barRect.right + pad,
                    barRect.bottom + pad
                );
                const float layerW = std::max(
                    layer.layerRect.right - layer.layerRect.left, 1.0f
                );
                const float layerH = std::max(
                    layer.layerRect.bottom - layer.layerRect.top, 1.0f
                );
                layer.source = acquireGlowScratch(layerW, layerH);
                layer.blur = acquireGlowEffect();
                const int passes
                    = std::clamp(
                        barDecor.glowConcentrationForState(covered), 0, 2
                    ) + 1;
                for (int pass = 0; pass < passes; ++pass) {
                    layer.sigmas.push_back(
                        radius - pass * radius / passes
                    );
                }
                context->SetTarget(layer.source);
                context->BeginDraw();
                context->Clear(D2D1::ColorF(0.0f, 0.0f));
                context->SetTransform(D2D1::Matrix3x2F::Translation(
                    -layer.layerRect.left, -layer.layerRect.top
                ));
                const PaintStyle &decorPaint = covered
                    ? barDecor.afterDecorPaint
                    : barDecor.beforeDecorPaint;
                const RgbaColor &decorColor = covered
                    ? barDecor.afterDecor
                    : barDecor.beforeDecor;
                D2D1_RECT_F groupRect = volumeBarRectAt(0);
                for (int other = 1; other < signalGeometry.count; ++other) {
                    const D2D1_RECT_F otherRect = volumeBarRectAt(other);
                    groupRect = D2D1::RectF(
                        std::min(groupRect.left, otherRect.left),
                        std::min(groupRect.top, otherRect.top),
                        std::max(groupRect.right, otherRect.right),
                        std::max(groupRect.bottom, otherRect.bottom)
                    );
                }
                Microsoft::WRL::ComPtr<ID2D1Brush> decorBrush = paintBrush(
                    decorPaint, barBrushRect(decorPaint, groupRect), decorColor
                );
                decorBrush->SetOpacity(
                    groupOpacityBase * animation.opacity
                );
                context->DrawRoundedRectangle(
                    volumeBarRoundedRectAt(index),
                    decorBrush.Get(),
                    glowPen
                );
                checkHr(
                    context->EndDraw(),
                    "ID2D1DeviceContext::EndDraw(volume bar glow source)",
                    device_
                );
                layer.blur->SetInput(0, layer.source);
                layer.barIndex = index;
                volumeBarGlowLayers.push_back(std::move(layer));
            }
        }

        // auto 档形状灯：灯形 primitive（与 _draw_lit_shape_raw / Painter 的
        // _lit_shape_path 同口径）与发光源预烘焙。灯体绘制在行级图层之外
        // （lineOpacityLayer.pop() 之后），这里只备好 primitive 与源位图。
        auto litLampShapeGeometry = [&]() -> ID2D1PathGeometry * {
            // 星型/音符路径按 (litStyle, size) 缓存（configure 时随场景清空）；
            // 单位坐标 0..size，绘制点平移到灯位。
            if (style.litStyle != "star" && style.litStyle != "note8"
                && style.litStyle != "note16" && style.litStyle != "notepair") {
                return nullptr;
            }
            const auto key = std::make_pair(style.litStyle, shapeGeometry.size);
            const auto found = impl_->lampShapeGeometries.find(key);
            if (found != impl_->lampShapeGeometries.end()) {
                return found->second.Get();
            }
            Microsoft::WRL::ComPtr<ID2D1PathGeometry> geometry =
                direct2d::lampShapeGeometry(
                    device_.d2dFactory(), style.litStyle, shapeGeometry.size, device_
                );
            ID2D1PathGeometry *raw = geometry.Get();
            impl_->lampShapeGeometries[key] = std::move(geometry);
            return raw;
        };
        auto litHighlightEllipse = [&](const D2D1_RECT_F &rect) {
            // 高光锚点按形状适配（镜像 Painter 的 _lit_highlight_geometry）：
            // 星型取星核上部、音符取符头（组合取左符头）；圆/方/圆角维持
            // 原左上口径。音符半径 = 符头短半轴的一半。
            const float size = shapeGeometry.size;
            if (style.litStyle == "star") {
                return D2D1::Ellipse(
                    D2D1::Point2F(
                        rect.left + (rect.right - rect.left) * 0.5f,
                        rect.top + (rect.bottom - rect.top) * 0.36f
                    ),
                    size * 0.10f,
                    size * 0.10f
                );
            }
            if (style.litStyle == "note8" || style.litStyle == "note16") {
                return D2D1::Ellipse(
                    D2D1::Point2F(
                        rect.left + (rect.right - rect.left) * 0.29f,
                        rect.top + (rect.bottom - rect.top) * 0.745f
                    ),
                    size * 0.06f,
                    size * 0.06f
                );
            }
            if (style.litStyle == "notepair") {
                return D2D1::Ellipse(
                    D2D1::Point2F(
                        rect.left + (rect.right - rect.left) * 0.20f,
                        rect.top + (rect.bottom - rect.top) * 0.705f
                    ),
                    size * 0.055f,
                    size * 0.055f
                );
            }
            return D2D1::Ellipse(
                D2D1::Point2F(
                    rect.left + size * 0.34f,
                    rect.top + size * 0.34f
                ),
                size * 0.16f,
                size * 0.16f
            );
        };
        auto litLampRectAt = [&](int index) {
            const bool active = index == shapeState.activeIndex;
            const float x = style.litOffsetX
                + static_cast<float>(index)
                    * (shapeGeometry.size * 1.5f + shapeGeometry.tracking)
                + (active ? shapeState.dx : 0.0f);
            const float y = shapeGroupY + (active ? shapeState.dy : 0.0f);
            return D2D1::RectF(
                x, y, x + shapeGeometry.size, y + shapeGeometry.size
            );
        };
        auto litLampGroupRect = [&]() {
            // 渐变/图片填充画刷跨度取全部 count 个槽位（基准位）：按可见
            // 灯（0..activeIndex）取并集会随熄灭收缩、渐变被逐帧重新压缩
            // ——整组配色随灯减少漂移（镜像 Painter 的全槽 group_rect）。
            D2D1_RECT_F groupRect = litLampRectAt(0);
            for (int index = 1; index < shapeGeometry.count; ++index) {
                const D2D1_RECT_F rect = litLampRectAt(index);
                groupRect = D2D1::RectF(
                    std::min(groupRect.left, rect.left),
                    std::min(groupRect.top, rect.top),
                    std::max(groupRect.right, rect.right),
                    std::max(groupRect.bottom, rect.bottom)
                );
            }
            return groupRect;
        };
        auto strokeLitDecorShape = [&](
            const D2D1_RECT_F &rect, ID2D1Brush *brush, float penWidth
        ) {
            if (style.litStyle == "square") {
                context->DrawRectangle(rect, brush, penWidth);
            } else if (style.litStyle == "rounded") {
                const float radius = std::max(
                    (rect.right - rect.left) * 0.22f, 1.0f
                );
                context->DrawRoundedRectangle(
                    D2D1::RoundedRect(rect, radius, radius), brush, penWidth
                );
            } else if (ID2D1PathGeometry *lampPath = litLampShapeGeometry()) {
                // 单位坐标几何：平移到灯位后描边（并集轮廓，无接缝内线）。
                D2D1_MATRIX_3X2_F previous;
                context->GetTransform(&previous);
                context->SetTransform(
                    D2D1::Matrix3x2F::Translation(rect.left, rect.top)
                    * previous
                );
                context->DrawGeometry(lampPath, brush, penWidth);
                context->SetTransform(previous);
            } else {
                const D2D1_ELLIPSE ellipse = D2D1::Ellipse(
                    D2D1::Point2F(
                        (rect.left + rect.right) * 0.5f,
                        (rect.top + rect.bottom) * 0.5f
                    ),
                    (rect.right - rect.left) * 0.5f,
                    (rect.bottom - rect.top) * 0.5f
                );
                context->DrawEllipse(ellipse, brush, penWidth);
            }
        };
        auto fillLitDecorShape = [&](
            const D2D1_RECT_F &rect, ID2D1Brush *brush
        ) {
            if (style.litStyle == "square") {
                context->FillRectangle(rect, brush);
            } else if (style.litStyle == "rounded") {
                const float radius = std::max(
                    (rect.right - rect.left) * 0.22f, 1.0f
                );
                context->FillRoundedRectangle(
                    D2D1::RoundedRect(rect, radius, radius), brush
                );
            } else if (ID2D1PathGeometry *lampPath = litLampShapeGeometry()) {
                D2D1_MATRIX_3X2_F previous;
                context->GetTransform(&previous);
                context->SetTransform(
                    D2D1::Matrix3x2F::Translation(rect.left, rect.top)
                    * previous
                );
                context->FillGeometry(lampPath, brush);
                context->SetTransform(previous);
            } else {
                const D2D1_ELLIPSE ellipse = D2D1::Ellipse(
                    D2D1::Point2F(
                        (rect.left + rect.right) * 0.5f,
                        (rect.top + rect.bottom) * 0.5f
                    ),
                    (rect.right - rect.left) * 0.5f,
                    (rect.bottom - rect.top) * 0.5f
                );
                context->FillEllipse(ellipse, brush);
            }
        };
        if (litAutoDecorated
            && shapeState.visible
            && shapeState.activeIndex >= 0
            && litDecor.decorationKindForState(true) == "glow"
            && style.litOpacity > 0.0f) {
            const float litGlowBase = litDecorStroke2Width > 0.0f
                ? litDecorStrokeWidth + litDecorStroke2Width
                : litDecorStrokeWidth;
            const D2D1_RECT_F litGroupRectForBrushes = litLampGroupRect();
            for (int index = 0; index <= shapeState.activeIndex; ++index) {
                const int radius = static_cast<int>(std::lround(
                    std::max(0.0f, litDecor.glowAfterRadius * litDecorScale)
                ));
                if (radius <= 0) {
                    continue;
                }
                const D2D1_RECT_F lampRect = litLampRectAt(index);
                const float glowPen = std::max(
                    1.0f, litGlowBase + static_cast<float>(radius)
                );
                const float pad = std::ceil(
                    glowPen / 2.0f + static_cast<float>(radius) * 3.0f
                ) + 2.0f;
                VolumeBarGlowLayer layer;
                layer.layerRect = D2D1::RectF(
                    lampRect.left - pad,
                    lampRect.top - pad,
                    lampRect.right + pad,
                    lampRect.bottom + pad
                );
                const float layerW = std::max(
                    layer.layerRect.right - layer.layerRect.left, 1.0f
                );
                const float layerH = std::max(
                    layer.layerRect.bottom - layer.layerRect.top, 1.0f
                );
                layer.source = acquireGlowScratch(layerW, layerH);
                layer.blur = acquireGlowEffect();
                const int passes
                    = std::clamp(
                        litDecor.glowConcentrationForState(true), 0, 2
                    ) + 1;
                for (int pass = 0; pass < passes; ++pass) {
                    layer.sigmas.push_back(radius - pass * radius / passes);
                }
                context->SetTarget(layer.source);
                context->BeginDraw();
                context->Clear(D2D1::ColorF(0.0f, 0.0f));
                context->SetTransform(D2D1::Matrix3x2F::Translation(
                    -layer.layerRect.left, -layer.layerRect.top
                ));
                // 组级/逐灯透明度由合成期的图层承载（镜像 Painter 的整组
                // 离屏合成），源烘焙恒满强度。
                Microsoft::WRL::ComPtr<ID2D1Brush> decorBrush = paintBrush(
                    litDecor.afterDecorPaint,
                    litGroupRectForBrushes,
                    litDecor.afterDecor
                );
                strokeLitDecorShape(lampRect, decorBrush.Get(), glowPen);
                checkHr(
                    context->EndDraw(),
                    "ID2D1DeviceContext::EndDraw(lit glow source)",
                    device_
                );
                layer.blur->SetInput(0, layer.source);
                layer.barIndex = index;
                litGlowLayers.push_back(std::move(layer));
            }
        }

        // ------------------------------------------------------------------
        // 2026-09 装饰粒子（back=涟漪光环垫底 / front=星光·音符·闪烁）与
        // 唱字描边闪光。轨迹/时序与 Python particles.py / painter.py 镜像。
        // ------------------------------------------------------------------
        auto drawFxBursts = [&](bool front) {
            if (line->bursts.empty() || style.vertical) {
                return;
            }
            const float lineHeight = line->ascent + line->descent;
            D2D1_MATRIX_3X2_F previousTransform =
                D2D1::Matrix3x2F::Identity();
            context->GetTransform(&previousTransform);
            for (const ParticleBurst &burst : line->bursts) {
                if (burst.front != front) {
                    continue;
                }
                float originX = 0.0f;
                float originY = 0.0f;
                float boxW = 0.0f;
                float boxH = 0.0f;
                if (burst.anchor == "char"
                    && burst.charIndex >= 0
                    && static_cast<std::size_t>(burst.charIndex)
                        < line->chars.size()) {
                    // 与 utopia 逐字矩阵同源：pivotX/pivotY 是已验证的字形
                    // 中心坐标系；left/right 是墨水边界（含 wipe pad）。
                    // 唱字粒子（twinkle/note）与逐字涟漪都锚在各自字符上，
                    // 窗口从该字开始唱时打开——天然「叠加在正在唱的字上」。
                    const Impl::CachedChar &anchor =
                        line->chars[static_cast<std::size_t>(burst.charIndex)];
                    originX = anchor.pivotX;
                    originY = anchor.pivotY;
                    boxW = std::max(anchor.right - anchor.left, 1.0f);
                    boxH = lineHeight;
                    // 盖在已唱字下沿，为中心锚点以外的掌垫留出半个精灵。
                    if (burst.kind == "paw_stamp") originY += boxH * .5f + burst.sizePx * .63f;
                } else {
                    // 行锚点用 fillBounds（对齐/智能水平同款行盒）。
                    const auto content = lineContentBounds(*line);
                    originX = (content.left + content.right) * 0.5f;
                    originY = (line->descent - line->ascent) * 0.5f;
                    // sparkle 需要整行盒：粒子铺满整句并按横向位置扫过。
                    boxW = std::max(
                        content.right - content.left, 1.0f
                    );
                    boxH = lineHeight;
                }
                const std::string spriteName = burst.sprite.empty()
                    ? std::string(fxSpriteForKind(burst.kind))
                    : burst.sprite;
                const auto spriteIt = impl_->fxSpriteGeometries.find(
                    spriteName
                );
                if (spriteIt == impl_->fxSpriteGeometries.end()
                    || !spriteIt->second) {
                    continue;
                }
                // 2026-10 装饰规格：hasPaint 时按完整 PaintStyle 绘制——
                // 填充/描边/二重描边（二重描边宽 = 描边+二重描边，与文字
                // 层叠及 CPU painter 同口径）。笔刷逻辑坐标用 sprite 的
                // em 空间（±500），随下面的世界变换（缩放/旋转/平移）走。
                // 涟漪 + 非横向渐变（纵向渐变/拼色）→ 径向映射：渐变轴
                // 映射到半径方向，每颗环按扩散进度在渐变轴上采样一个实心
                // 色（内圈新环=起点色、外圈老环=终点色，镜像 painter 的
                // 径向采样；环色随生命期变化，不走静态笔刷/精灵）。
                const bool radialRing =
                    burst.hasPaint
                    && burst.kind == "ripple"
                    && (burst.fill.mode == "gradient_vertical"
                        || burst.fill.mode == "split_vertical");
                // 横向渐变（任意层）→ 行级映射：文字的横向渐变以整行
                // fillBounds 为跨度，粒子按其在行内的横向位置采样实心色
                //（量化 1/32，镜像 painter；逐粒子换色不走静态笔刷）。
                const bool lineMapped =
                    burst.hasPaint
                    && (burst.fill.mode == "gradient_horizontal"
                        || (burst.strokeWidth >= 1.0f
                            && burst.stroke.mode == "gradient_horizontal")
                        || (burst.stroke2Width >= 1.0f
                            && burst.stroke2.mode == "gradient_horizontal"));
                const D2D1_RECT_F emRect = D2D1::RectF(
                    -500.0f, -500.0f, 500.0f, 500.0f
                );
                Microsoft::WRL::ComPtr<ID2D1Brush> fillBrush;
                Microsoft::WRL::ComPtr<ID2D1Brush> strokeBrush;
                Microsoft::WRL::ComPtr<ID2D1Brush> stroke2Brush;
                float strokeEm = 0.0f;
                float stroke2Em = 0.0f;
                Microsoft::WRL::ComPtr<ID2D1StrokeStyle> roundStyle;
            // 层笔刷按 (PaintStyle × 回退色) 缓存（LRU，随场景失效）
            // ——同一「粒子+角色组合」全帧复用，逐帧重建渐变/实心笔刷
            // 曾是性能大头；分支外定义，单独颜色档与径向涟漪环也走它。
            const auto layerBrush =
                    [&](const PaintStyle &paint)
                    -> Microsoft::WRL::ComPtr<ID2D1Brush> {
                        for (std::size_t index = 0;
                             index < impl_->fxPaintBrushes.size();
                             ++index) {
                            auto &entry = impl_->fxPaintBrushes[index];
                            if (entry.paint == paint
                                && entry.fallback == burst.color
                                && entry.brush) {
                                // LRU：命中挪到尾部。
                                if (index + 1
                                    != impl_->fxPaintBrushes.size()) {
                                    auto moved = std::move(entry);
                                    impl_->fxPaintBrushes.erase(
                                        impl_->fxPaintBrushes.begin()
                                        + static_cast<
                                            std::ptrdiff_t>(index)
                                    );
                                    impl_->fxPaintBrushes.push_back(
                                        std::move(moved)
                                    );
                                }
                                return impl_->fxPaintBrushes.back()
                                    .brush;
                            }
                        }
                        Microsoft::WRL::ComPtr<ID2D1Brush> created =
                            createPaintBrush(
                                context, paint, emRect, burst.color,
                                device_, imageForPaint(paint), 0.0f, 0.0f,
                                nullptr, 1.0f
                            );
                        if (created) {
                            if (impl_->fxPaintBrushes.size() >= 64) {
                                impl_->fxPaintBrushes.erase(
                                    impl_->fxPaintBrushes.begin()
                                );
                            }
                            impl_->fxPaintBrushes.push_back(
                                decltype(impl_->fxPaintBrushes)
                                    ::value_type{
                                        paint, burst.color, created
                                    }
                            );
                        }
                        return created;
                    };
                if (burst.hasPaint) {
                    strokeEm = burst.sizePx > 0.0f
                        ? burst.strokeWidth / burst.sizePx * 1000.0f
                        : 0.0f;
                    stroke2Em = burst.sizePx > 0.0f
                        ? burst.stroke2Width / burst.sizePx * 1000.0f
                        : 0.0f;
                    // 径向环跳过静态填充笔刷（逐粒子换色）；行级映射
                    // 时仅非横向填充需要静态笔刷。宽度为 0 的描边层不建。
                    if (!radialRing
                        && burst.fill.mode != "gradient_horizontal") {
                        fillBrush = layerBrush(burst.fill);
                    }
                    if (strokeEm >= 1.0f
                        && burst.stroke.mode != "gradient_horizontal") {
                        strokeBrush = layerBrush(burst.stroke);
                    }
                    if (stroke2Em >= 1.0f
                        && burst.stroke2.mode != "gradient_horizontal") {
                        stroke2Brush = layerBrush(burst.stroke2);
                    }
                    if ((strokeEm >= 1.0f || stroke2Em >= 1.0f
                            || (burst.hasDecor
                                && burst.decorKind == "glow"))
                        && !impl_->fxRoundStrokeStyle) {
                        // 圆角连接/端点（painter QPen RoundJoin/RoundCap
                        // 同款）；按 Impl 缓存，随本实例 factory 生命周期。
                        const D2D1_STROKE_STYLE_PROPERTIES properties =
                            D2D1::StrokeStyleProperties(
                                D2D1_CAP_STYLE_ROUND,
                                D2D1_CAP_STYLE_ROUND,
                                D2D1_CAP_STYLE_ROUND,
                                D2D1_LINE_JOIN_ROUND,
                                10.0f,
                                D2D1_DASH_STYLE_SOLID,
                                0.0f
                            );
                        device_.d2dFactory()->CreateStrokeStyle(
                            properties,
                            nullptr,
                            0,
                            impl_->fxRoundStrokeStyle.ReleaseAndGetAddressOf()
                        );
                    }
                    roundStyle = impl_->fxRoundStrokeStyle;
                } else {
                    // 单独颜色档：合成 solid PaintStyle 走同一把 LRU——
                    // 实心笔刷也按颜色缓存，逐帧零创建（所有粒子类型、
                    // 所有颜色档统一走这一个缓存）。
                    fillBrush = layerBrush(solidPaint(burst.color));
                }
                const bool hasCharColors =
                    !burst.charColors.empty() && !line->chars.empty();
                for (const FxParticle &particle : burstParticlesAt(
                    burst, tMs, originX, originY, boxW, boxH
                )) {
                    if (particle.alpha <= 0.0f || particle.sizePx <= 0.0f) {
                        continue;
                    }
                    // 行向量约定：左矩阵先作用。sprite em 空间先缩放到目标
                    // 尺寸、再旋转、再平移到 line 空间粒子位置、最后叠行级
                    // 变换；顺序写反会把粒子位置一并缩放，全部塌回行原点。
                    const auto particleTransform = [&](float scaleMul) {
                        return D2D1::Matrix3x2F::Scale(
                            particle.sizePx / 1000.0f
                                * particle.stretchX * scaleMul,
                            particle.sizePx / 1000.0f
                                * particle.stretchY * scaleMul
                        )
                            * D2D1::Matrix3x2F::Rotation(
                                particle.rotationDeg
                            )
                            * D2D1::Matrix3x2F::Translation(
                                particle.x, particle.y
                            )
                            * previousTransform;
                    };
                    context->SetTransform(particleTransform(1.0f));
                    const float alpha = std::clamp(
                        particle.alpha * globalOpacity, 0.0f, 1.0f
                    );
                    if (burst.hasDecor) {
                        // 装饰层（取色层级「+装饰/全有」，镜像 painter）：
                        // kind 由来源角色方案的 decoration_kind 选定——
                        // shadow=行空间常量偏移剪影（外层轮廓笔宽 = 描边+
                        // 二重描边，与 paint_shadow_silhouette 同口径）；
                        // glow=多级描边近似弥散晕（与 kGlowHaloStrokes 转场
                        // 配方同源，浓度档决定叠加趟数）。
                        const auto decorTransform = [&](float dx, float dy) {
                            return D2D1::Matrix3x2F::Scale(
                                particle.sizePx / 1000.0f
                                    * particle.stretchX,
                                particle.sizePx / 1000.0f
                                    * particle.stretchY
                            )
                                * D2D1::Matrix3x2F::Rotation(
                                    particle.rotationDeg
                                )
                                * D2D1::Matrix3x2F::Translation(dx, dy)
                                * previousTransform;
                        };
                        const auto decorBrush = layerBrush(burst.decor);
                        if (decorBrush
                            && burst.decorKind == "shadow") {
                            context->SetTransform(decorTransform(
                                particle.x + burst.decorOffsetX,
                                particle.y + burst.decorOffsetY
                            ));
                            decorBrush->SetOpacity(alpha);
                            const float outerEm = burst.sizePx > 0.0f
                                ? (burst.strokeWidth + burst.stroke2Width)
                                    / burst.sizePx * 1000.0f
                                : 0.0f;
                            if (outerEm >= 1.0f && roundStyle) {
                                context->DrawGeometry(
                                    spriteIt->second.Get(),
                                    decorBrush.Get(),
                                    outerEm,
                                    roundStyle.Get()
                                );
                            }
                            context->FillGeometry(
                                spriteIt->second.Get(), decorBrush.Get()
                            );
                            // 装饰只借一次变换：恢复主绘制变换。
                            context->SetTransform(decorTransform(
                                particle.x, particle.y
                            ));
                        } else if (decorBrush
                            && burst.decorKind == "glow"
                            && burst.decorRadius > 0.0f
                            && roundStyle) {
                            context->SetTransform(decorTransform(
                                particle.x, particle.y
                            ));
                            const float spreadEm = burst.sizePx > 0.0f
                                ? burst.decorRadius / burst.sizePx * 1000.0f
                                : 0.0f;
                            const int passes = std::max(
                                burst.decorConcentration + 1, 1
                            );
                            for (int passIndex = 0; passIndex < passes;
                                 ++passIndex) {
                                const float passRadius =
                                    spreadEm
                                    * static_cast<float>(
                                        passes - passIndex
                                    )
                                    / static_cast<float>(passes);
                                if (passRadius <= 0.0f) {
                                    continue;
                                }
                                for (const GlowHaloStroke &halo
                                     : kGlowHaloStrokes) {
                                    const float widthEm =
                                        passRadius * halo.widthEm;
                                    if (widthEm < 0.5f) {
                                        continue;
                                    }
                                    decorBrush->SetOpacity(
                                        alpha * halo.strength
                                    );
                                    context->DrawGeometry(
                                        spriteIt->second.Get(),
                                        decorBrush.Get(),
                                        widthEm,
                                        roundStyle.Get()
                                    );
                                }
                            }
                            context->SetTransform(decorTransform(
                                particle.x, particle.y
                            ));
                        }
                    }
                    if (hasCharColors) {
                        // 行锚点星光逐字取色：落点 → 最近字符（中点划分，
                        // 越界钳首末），取该字角色颜色；动画/扫过轨迹不变。
                        std::size_t index = 0;
                        const std::size_t charTotal = line->chars.size();
                        for (std::size_t probe = 0; probe < charTotal;
                             ++probe) {
                            const Impl::CachedChar &probeChar =
                                line->chars[probe];
                            const float mid =
                                (probeChar.left + probeChar.right) * 0.5f;
                            if (particle.x < mid) {
                                break;
                            }
                            index = probe;
                        }
                        const std::size_t colorIndex = std::min(
                            index, burst.charColors.size() - 1
                        );
                        const auto charBrush = layerBrush(
                            solidPaint(burst.charColors[colorIndex])
                        );
                        if (charBrush) {
                            charBrush->SetOpacity(alpha);
                            context->FillGeometry(
                                spriteIt->second.Get(), charBrush.Get()
                            );
                        }
                        continue;
                    }
                    if (!burst.hasPaint) {
                        if (fillBrush) {
                            // 火舌边缘柔化（镜像 painter 双层半影）：同剪影
                            // 放大 1.55×、透明度 20% 画在主剪影之下，近似
                            // Aeg 模板 \blur，压掉硬边“树叶”感。
                            if (
                                burst.kind == "flame"
                                || burst.kind == "flame_alt"
                            ) {
                                const bool wideBody =
                                    burst.kind == "flame";
                                context->SetTransform(
                                    particleTransform(
                                        wideBody ? 1.70f : 1.50f
                                    )
                                );
                                fillBrush->SetOpacity(
                                    alpha * (wideBody ? 0.24f : 0.18f)
                                );
                                context->FillGeometry(
                                    spriteIt->second.Get(), fillBrush.Get()
                                );
                                context->SetTransform(
                                    particleTransform(1.0f)
                                );
                            }
                            fillBrush->SetOpacity(alpha);
                            context->FillGeometry(
                                spriteIt->second.Get(), fillBrush.Get()
                            );
                        }
                        continue;
                    }
                    if (lineMapped) {
                        // 行内横向位置 → 渐变轴采样（量化 1/32 与 painter
                        // 同口径）；横向层用采样实心笔刷（走 LRU），其余
                        // 层用已缓存的静态笔刷。
                        const float boundsWidth = std::max(
                            line->fillBounds.right - line->fillBounds.left,
                            1.0f
                        );
                        float fraction =
                            (particle.x - line->fillBounds.left)
                            / boundsWidth;
                        fraction = std::clamp(fraction, 0.0f, 1.0f);
                        fraction = std::min(
                            std::round(fraction * 32.0f), 32.0f
                        ) / 32.0f;
                        const auto mappedBrush =
                            [&](const PaintStyle &paint)
                                -> Microsoft::WRL::ComPtr<ID2D1Brush> {
                            if (paint.mode != "gradient_horizontal") {
                                return nullptr;
                            }
                            return layerBrush(
                                solidPaint(paintColorAt(paint, fraction))
                            );
                        };
                        if (stroke2Em >= 1.0f && roundStyle) {
                            const auto b2 = mappedBrush(burst.stroke2);
                            if (b2 || stroke2Brush) {
                                (b2 ? b2 : stroke2Brush)->SetOpacity(alpha);
                                context->DrawGeometry(
                                    spriteIt->second.Get(),
                                    (b2 ? b2 : stroke2Brush).Get(),
                                    strokeEm + stroke2Em,
                                    roundStyle.Get()
                                );
                            }
                        }
                        if (strokeEm >= 1.0f && roundStyle) {
                            const auto b1 = mappedBrush(burst.stroke);
                            if (b1 || strokeBrush) {
                                (b1 ? b1 : strokeBrush)->SetOpacity(alpha);
                                context->DrawGeometry(
                                    spriteIt->second.Get(),
                                    (b1 ? b1 : strokeBrush).Get(),
                                    strokeEm,
                                    roundStyle.Get()
                                );
                            }
                        }
                        if (fillBrush
                            || burst.fill.mode == "gradient_horizontal") {
                            const auto bf = mappedBrush(burst.fill);
                            const auto &brush = bf ? bf : fillBrush;
                            if (brush) {
                                brush->SetOpacity(alpha);
                                context->FillGeometry(
                                    spriteIt->second.Get(), brush.Get()
                                );
                            }
                        }
                        continue;
                    }
                    if (radialRing) {
                        // 环半径由 0.25×size 扩散到 1.10×size：进度 =
                        // (sizePx/sizeBurst - 0.25)/0.85（恰为求值器的
                        // eased），量化 1/32 档与 CPU painter 同口径。
                        float eased =
                            (particle.sizePx / std::max(burst.sizePx, 1.0f)
                             - 0.25f)
                            / 0.85f;
                        eased = std::clamp(eased, 0.0f, 1.0f);
                        eased = std::min(
                            std::round(eased * 32.0f), 32.0f
                        ) / 32.0f;
                        const RgbaColor sampled = paintColorAt(
                            burst.fill, eased
                        );
                        const auto ringBrush =
                            layerBrush(solidPaint(sampled));
                        if (ringBrush) {
                            ringBrush->SetOpacity(alpha);
                            context->FillGeometry(
                                spriteIt->second.Get(), ringBrush.Get()
                            );
                        }
                        continue;
                    }
                    if (stroke2Em >= 1.0f && stroke2Brush && roundStyle) {
                        stroke2Brush->SetOpacity(alpha);
                        context->DrawGeometry(
                            spriteIt->second.Get(),
                            stroke2Brush.Get(),
                            strokeEm + stroke2Em,
                            roundStyle.Get()
                        );
                    }
                    if (strokeEm >= 1.0f && strokeBrush && roundStyle) {
                        strokeBrush->SetOpacity(alpha);
                        context->DrawGeometry(
                            spriteIt->second.Get(),
                            strokeBrush.Get(),
                            strokeEm,
                            roundStyle.Get()
                        );
                    }
                    if (fillBrush) {
                        fillBrush->SetOpacity(alpha);
                        context->FillGeometry(
                            spriteIt->second.Get(), fillBrush.Get()
                        );
                    }
                }
            }
            context->SetTransform(previousTransform);
        };
        if (particleExitTail || particleEntryPrelude) {
            // 显示窗之外只画粒子：退场尾奏（文字已隐、粒子续播到自然
            // 终点）或入场预演（文字尚未出现、粒子已提前发射）；全部
            // 文字管线（正文/注音/发光/描边闪光）跳过。空内容早退会清屏，
            // 所以本通道自行 BeginDraw/EndDraw 并标记已渲染。
            context->SetTarget(targetBitmap);
            context->SetTransform(D2D1::Matrix3x2F::Identity());
            context->BeginDraw();
            if (!renderedAnyLine && !frameCleared) {
                // 行背景带已在帧首清过底：这里再清会把带子一起擦掉。
                context->Clear(D2D1::ColorF(0.0f, 0.0f));
                frameCleared = true;
            }
            context->SetTransform(
                withViewport(D2D1::Matrix3x2F::Translation(dx, dy))
            );
            drawFxBursts(false);
            drawFxBursts(true);
            checkHr(
                context->EndDraw(),
                "ID2D1DeviceContext::EndDraw(particle only)",
                device_
            );
            renderedAnyLine = true;
            continue;
        }
        const auto drawTransitionHalo = [&](const auto &animation, bool bright,
            float groupAlpha, auto fill, auto strokePath) {
            if (animation.glowAlpha <= 0.0f || animation.glowRadiusEm <= 0.0f) {
                return;
            }
            D2D1_MATRIX_3X2_F previousTransform;
            context->GetTransform(&previousTransform);
            const float font = std::max(line->style.fontSize, 1.0f);
            if (bright) {
                // 辉光浮现/消散：细密横向回声——每侧 N 个字形重影
                // 副本、固定间距、亮度几何衰减（镜像 painter）。
                // 光晕独立于 core 透明度（出生帧呈现纯辉光）。
                float decay = 1.0f;
                for (int k = 1; k <= kGlowEchoCopies; ++k) {
                    decay *= kGlowEchoDecay;
                    const float offset = kGlowEchoPitchEm
                        * animation.glowRadiusEm * font
                        * static_cast<float>(k);
                    if (offset < 0.5f) {
                        continue;
                    }
                    const float alpha = std::clamp(
                        animation.glowAlpha * decay * groupAlpha,
                        0.0f,
                        1.0f
                    );
                    if (alpha <= 0.008f) {
                        break;
                    }
                    Microsoft::WRL::ComPtr<ID2D1SolidColorBrush> brush;
                    if (SUCCEEDED(context->CreateSolidColorBrush(
                            D2D1::ColorF(1.0f, 1.0f, 1.0f, alpha),
                            brush.ReleaseAndGetAddressOf()
                        ))) {
                        context->SetTransform(
                            previousTransform
                                * D2D1::Matrix3x2F::Translation(offset, 0.0f)
                        );
                        fill(brush.Get());
                        context->SetTransform(
                            previousTransform
                                * D2D1::Matrix3x2F::Translation(-offset, 0.0f)
                        );
                        fill(brush.Get());
                    }
                }
                context->SetTransform(previousTransform);
                return;
            }
            for (const GlowHaloStroke &stroke : kGlowHaloStrokes) {
                const float width = animation.glowRadiusEm
                    * stroke.widthEm * font;
                if (width < 0.5f) {
                    continue;
                }
                const float alpha = std::clamp(
                    animation.opacity * animation.glowAlpha
                        * stroke.strength * groupAlpha,
                    0.0f,
                    1.0f
                );
                if (alpha <= 0.0f) {
                    continue;
                }
                Microsoft::WRL::ComPtr<ID2D1SolidColorBrush> brush;
                if (SUCCEEDED(context->CreateSolidColorBrush(
                        D2D1::ColorF(1.0f, 1.0f, 1.0f, alpha),
                        brush.ReleaseAndGetAddressOf()
                    ))) {
                    context->SetTransform(previousTransform);
                    strokePath(brush.Get(), width);
                }
            }
            context->SetTransform(previousTransform);
        };
        auto drawGlowHalo = [&]() {
            // 辉光浮现/消散（glow_in / glow_out）：多级圆角描边叠出近似高斯
            // 衰减的弥散白晕（镜像 painter._paint_transition_glow_halo），画在
            // 主文字之下。无几何变换，直接用行空间字形。
            if (style.vertical) {
                return;
            }
            if (activeCharacterTransition != "glow_in"
                && activeCharacterTransition != "glow_out"
                && activeCharacterTransition != "stretch_in"
                && activeCharacterTransition != "stretch_out") {
                return;
            }
            const bool bright = activeCharacterTransition == "glow_in"
                || activeCharacterTransition == "glow_out";
            D2D1_MATRIX_3X2_F previousTransform =
                D2D1::Matrix3x2F::Identity();
            context->GetTransform(&previousTransform);
            const float font = std::max(line->style.fontSize, 1.0f);
            const std::size_t textCount = line->chars.size();
            const std::size_t inlineCount = textCount
                + (signalState.visible ? static_cast<std::size_t>(barCount) : 0);
            for (std::size_t index = 0; index < inlineCount; ++index) {
                CharacterAnimationState animation;
                Microsoft::WRL::ComPtr<ID2D1TransformedGeometry> inlineGeometry;
                ID2D1Geometry *geometry = nullptr;
                if (index < textCount) {
                    animation = characterAnimationAt(index);
                    geometry = frameCharGeometries[index].Get();
                } else {
                    const int bar = static_cast<int>(index - textCount);
                    const auto rect = volumeBarRoundedRectAt(bar);
                    const float cx = (rect.rect.left + rect.rect.right) * 0.5f;
                    const float cy = (rect.rect.top + rect.rect.bottom) * 0.5f;
                    const auto geo = inlineGeometryAt(bar, barCount, cx);
                    animation.opacity = geo.opacity;
                    animation.glowAlpha = geo.glowAlpha * signalState.opacity;
                    animation.glowRadiusEm = geo.glowRadiusEm;
                    Microsoft::WRL::ComPtr<ID2D1RoundedRectangleGeometry> shape;
                    checkHr(device_.d2dFactory()->CreateRoundedRectangleGeometry(
                        rect, shape.ReleaseAndGetAddressOf()), "inline halo shape", device_);
                    const auto matrix = geoCharMatrix(geo, cx, cy);
                    checkHr(device_.d2dFactory()->CreateTransformedGeometry(
                        shape.Get(), &matrix,
                        inlineGeometry.ReleaseAndGetAddressOf()), "inline halo transform", device_);
                    geometry = inlineGeometry.Get();
                }
                if (animation.glowAlpha <= 0.0f
                    || animation.glowRadiusEm <= 0.0f) {
                    continue;
                }
                // 用带逐字变换（横向拉伸）的本帧几何，光晕随光条一起被拉伸。
                if (geometry == nullptr) {
                    continue;
                }
                drawTransitionHalo(animation, bright, globalOpacity,
                    [&](ID2D1Brush *brush) { context->FillGeometry(geometry, brush); },
                    [&](ID2D1Brush *brush, float width) { context->DrawGeometry(geometry, brush, width); });
            }
            context->SetTransform(previousTransform);
        };
        // 正文和注音共用亮度曲线；调用方提供各自的字形、时钟与动画透明度。
        auto drawFlashGlyph = [&](ID2D1Geometry *geometry, int startMs, float fontSize,
                                  float strokeWidth, float opacity) {
            const int elapsed = tMs - startMs;
            if (!geometry || opacity <= 0 || line->strokeFlashStrength <= 0
                || elapsed < 0 || elapsed >= kStrokeFlashMs) return;
            const float pulse = 1.0f - static_cast<float>(elapsed) / kStrokeFlashMs;
            const float width = std::max(strokeWidth, fontSize * kStrokeFlashMinWidthEm)
                * (1.0f + kStrokeFlashWidthBoost * pulse);
            const float alpha = kStrokeFlashAlpha * pulse * opacity * line->strokeFlashStrength;
            Microsoft::WRL::ComPtr<ID2D1SolidColorBrush> brush;
            if (SUCCEEDED(context->CreateSolidColorBrush(D2D1::ColorF(1.f, 1.f, 1.f, alpha),
                                                         brush.ReleaseAndGetAddressOf())))
                context->DrawGeometry(geometry, brush.Get(), width);
        };
        ID2D1Bitmap1 *noiseSource = nullptr;
        if (noiseCoverage < 64) {
            const auto size = impl_->noiseSource ? impl_->noiseSource->GetPixelSize() : D2D1::SizeU();
            if (size.width != static_cast<UINT32>(scene.width)
                || size.height != static_cast<UINT32>(scene.height)) {
                checkHr(context->CreateBitmap(D2D1::SizeU(scene.width, scene.height), nullptr,
                    0, bitmapProperties, impl_->noiseSource.ReleaseAndGetAddressOf()),
                    "CreateBitmap(noise source)", device_);
            }
            noiseSource = impl_->noiseSource.Get();
            if (!renderedAnyLine && !frameCleared) {
                context->SetTarget(targetBitmap);
                context->SetTransform(D2D1::Matrix3x2F::Identity());
                context->BeginDraw();
                context->Clear(D2D1::ColorF(0.0f, 0.0f));
                checkHr(context->EndDraw(), "EndDraw(noise frame clear)", device_);
                frameCleared = true;
            }
        }
        context->SetTarget(noiseSource ? noiseSource : targetBitmap);
        context->SetTransform(D2D1::Matrix3x2F::Identity());
        context->BeginDraw();
        if (noiseSource || (!renderedAnyLine && !frameCleared)) {
            context->Clear(D2D1::ColorF(0.0f, 0.0f));
            frameCleared = true;
        }
        // Everything the line puts on the final target belongs inside the
        // opacity layer; Clear must stay outside it.
        if (lineOpacityLayer.prepared()) {
            count(frameDiagnostics.layerPush);
            lineOpacityLayer.push();
        }
        // 背层装饰粒子（涟漪光环）垫在整行内容（含发光层）之下；辉光
        // 入退场的弥散光晕同样属于背层。
        if (!line->bursts.empty()) {
            context->SetTransform(
                withViewport(D2D1::Matrix3x2F::Translation(dx, dy))
            );
            drawFxBursts(false);
        }
        if (line->entryAnimation == "glow_in"
            || line->entryAnimation == "stretch_in"
            || line->exitAnimation == "glow_out"
            || line->exitAnimation == "stretch_out") {
            context->SetTransform(
                withViewport(D2D1::Matrix3x2F::Translation(dx, dy))
            );
            drawGlowHalo();
        }
        for (RubyGlowLayer &layer : rubyGlowLayers) {
            context->SetTransform(
                withViewport(
                    layer.hasTransform
                        ? layer.transform
                        : D2D1::Matrix3x2F::Identity()
                )
            );
            const D2D1_RECT_F imageRect = D2D1::RectF(
                layer.sourceRect.left + dx, layer.sourceRect.top + dy,
                layer.sourceRect.right + dx, layer.sourceRect.bottom + dy
            );
            for (int sigma : layer.sigmas) {
                checkHr(
                    layer.blur->SetValue(
                        D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION,
                        static_cast<float>(sigma)
                    ),
                    "ID2D1Effect::SetValue(ruby StandardDeviation)",
                    device_
                );
                context->DrawImage(
                    layer.blur,
                    D2D1::Point2F(imageRect.left, imageRect.top),
                    layer.effectRect
                );
            }
        }
        for (InlineGlowLayer &layer : inlineGlowLayers) {
            context->SetTransform(
                withViewport(
                    layer.hasTransform
                        ? layer.transform
                        : D2D1::Matrix3x2F::Identity()
                )
            );
            const D2D1_RECT_F imageRect = D2D1::RectF(
                layer.sourceRect.left + dx, layer.sourceRect.top + dy,
                layer.sourceRect.right + dx, layer.sourceRect.bottom + dy
            );
            if (layer.cachedOwned != nullptr) {
                // 缓存位图是预栅格化的：目标矩形必须像素对齐，否则
                // DrawBitmap 会做双线性重采样，光晕边缘变虚/变亮（而
                // 直绘路径的效果是在目标网格上过程式光栅化，无重采样）。
                // 取整带来 ≤0.5px 的光晕位置吸附，对模糊内容不可见。
                const D2D1_RECT_F alignedRect = D2D1::RectF(
                    std::round(imageRect.left),
                    std::round(imageRect.top),
                    std::round(imageRect.left)
                        + (layer.sourceRect.right - layer.sourceRect.left),
                    std::round(imageRect.top)
                        + (layer.sourceRect.bottom - layer.sourceRect.top)
                );
                context->DrawBitmap(
                    layer.cachedOwned.Get(),
                    alignedRect,
                    1.0f,
                    D2D1_INTERPOLATION_MODE_LINEAR
                );
                continue;
            }
            for (int sigma : layer.sigmas) {
                checkHr(
                    layer.blur->SetValue(
                        D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION,
                        static_cast<float>(sigma)
                    ),
                    "ID2D1Effect::SetValue(inline StandardDeviation)",
                    device_
                );
                context->DrawImage(
                    layer.blur,
                    D2D1::Point2F(imageRect.left, imageRect.top),
                    layer.effectRect
                );
            }
        }
        for (MainGlowLayer &layer : mainGlowLayers) {
            const D2D1_RECT_F glowImageRect = D2D1::RectF(
                layer.sourceRect.left + dx, layer.sourceRect.top + dy,
                layer.sourceRect.right + dx, layer.sourceRect.bottom + dy
            );
            for (int sigma : layer.sigmas) {
                context->SetTransform(lineViewportTransform);
                checkHr(
                    layer.blur->SetValue(
                        D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION,
                        static_cast<float>(sigma)
                    ),
                    "ID2D1Effect::SetValue(StandardDeviation)",
                    device_
                );
                context->DrawImage(
                    layer.blur,
                    D2D1::Point2F(glowImageRect.left, glowImageRect.top),
                    layer.effectRect
                );
            }
        }
        realizationBaseTransform = withViewport(
            D2D1::Matrix3x2F::Translation(dx, dy)
        );
        context->SetTransform(realizationBaseTransform);
        sharedInstanceTransformActive = false;

        auto drawShadowSilhouette = [&](ID2D1Geometry *geometry,
                                        ID2D1Geometry *animatedOuterGeometry,
                                        ID2D1Brush *brush,
                                        float strokeWidth, float stroke2Width,
                                        bool transformed) {
            const float outerWidth = stroke2Width > 0.0f
                ? std::max(strokeWidth, 0.0f) + stroke2Width
                : std::max(strokeWidth, 0.0f);
            // The visible second stroke is an outside-only ring. A shadow
            // needs the full expanded silhouette, including the primary edge.
            if (outerWidth > 0.0f) {
                context->DrawGeometry(geometry, brush, outerWidth);
            }
            context->FillGeometry(geometry, brush);
        };
        // 横排阴影跟随每个正文或读音单元的实际结束点，独立于下一字的绘制顺序。
        const auto horizontalShadowPhase = [&](const Impl::CachedChar &unit, bool leaving) {
            if (leaving) return N3WipePhase::After;
            if (tMs >= wipeEndMs(unit)) return N3WipePhase::After;
            if (tMs <= wipeStartMs(unit)) return N3WipePhase::Before;
            return noWipe ? N3WipePhase::Before : N3WipePhase::Wiping;
        };
        const auto pushHorizontalShadowClip = [&](float edge, bool after) {
            // 此时已应用该阶段的投影偏移，前后分别绘制字形在扫色线两侧的部分。
            const auto half = after != rtl
                ? D2D1::RectF(-1e6f, -1e6f, edge, 1e6f)
                : D2D1::RectF(edge, -1e6f, 1e6f, 1e6f);
            pushAxisAlignedClip(half, D2D1_ANTIALIAS_MODE_ALIASED);
        };
        auto drawLineShadowPhase = [&](bool after) {
            const bool beforeOnlyShadow =
                style.decorationKindForState(false) == "shadow"
                && style.decorationKindForState(true) != "shadow";
            bool pushedBeforeShadowClip = false;
            if (style.vertical && !after && beforeOnlyShadow) {
                // 走字前阴影/走字后非阴影：未唱侧才允许出现前态剪影，
                // 否则它会垫在已唱文字后面污染走字后画面。
                if (mainWipeComplete) {
                    return;
                }
                const float pad = std::max(style.strokeWidth, 0.0f)
                    + std::max(style.stroke2Width, 0.0f) + 4.0f;
                pushAxisAlignedClip(
                    directionalWipeClip(line->bounds, wipeEdge, pad, false),
                    D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                );
                pushedBeforeShadowClip = true;
            }
            if (line->hasInlineStyles || hasCharacterTransition
                || (!style.vertical && style.decorationKindForState(after) == "shadow")) {
                for (std::size_t charIndex = 0; charIndex < line->chars.size(); ++charIndex) {
                    const Impl::CachedChar &ch = line->chars[charIndex];
                    ID2D1Geometry *geometry = charGeometryAt(charIndex);
                    if (geometry == nullptr) {
                        continue;
                    }
                    const TextStyle &charStyle = ch.styleIndex >= 0
                        && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                        ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                        : style;
                    if (charStyle.decorationKindForState(after) != "shadow") {
                        continue;
                    }
                    const float charShadowOffsetX =
                        charStyle.shadowOffsetXForState(after);
                    const float charShadowOffsetY =
                        charStyle.shadowOffsetYForState(after);
                    // Zero displacement disables shadow, including its expanded
                    // stroke silhouette. Clipping it later can expose a rim.
                    if (charShadowOffsetX == 0.0f && charShadowOffsetY == 0.0f) {
                        continue;
                    }
                    // Match the body/ruby unit phase gate: the expanded outline
                    // extends past an unstarted character's resting wipe edge.
                    if (style.vertical && after && useUtopiaTransition
                        && wipePhaseAt(line->chars, charIndex) == N3WipePhase::Before) {
                        continue;
                    }
                    const CharacterAnimationState animationState = characterAnimationAt(charIndex);
                    N3WipePhase shadowPhase = N3WipePhase::Wiping;
                    if (!style.vertical) {
                        shadowPhase = horizontalShadowPhase(ch, animationState.utopiaExit);
                        if (shadowPhase == (after ? N3WipePhase::Before : N3WipePhase::After)) continue;
                    }
                    Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrushAt(
                        after ? charStyle.afterDecorPaint : charStyle.beforeDecorPaint,
                        mainPaintBounds(
                            after ? charStyle.afterDecorPaint
                                  : charStyle.beforeDecorPaint,
                            ch.styleIndex
                        ),
                        after ? charStyle.afterDecor : charStyle.beforeDecor,
                        charShadowOffsetX,
                        charShadowOffsetY
                    );
                    brush->SetOpacity(globalOpacity * characterOpacityAt(charIndex));
                    const D2D1_MATRIX_3X2_F charMatrix = animationState.matrix;
                    const float shadowX = animationState.transformed
                        ? charShadowOffsetX * charMatrix._11
                            + charShadowOffsetY * charMatrix._21
                        : charShadowOffsetX;
                    const float shadowY = animationState.transformed
                        ? charShadowOffsetX * charMatrix._12
                            + charShadowOffsetY * charMatrix._22
                        : charShadowOffsetY;
                    context->SetTransform(withViewport(
                        D2D1::Matrix3x2F::Translation(
                            dx + shadowX,
                            dy + shadowY
                        )
                    ));
                    bool pushedPhaseClip = false;
                    if (!style.vertical && shadowPhase == N3WipePhase::Wiping) {
                        // 几何变换后的字形用同一变换下的墨迹计算锋面，避免移位和翻转时阴影错位。
                        const float edge = useUtopiaTransition || animationState.transformed || animationState.opacity < 1.0f
                            ? utopiaCharWipe(charIndex).second : wipeCoordinateAt(ch);
                        pushHorizontalShadowClip(edge, after);
                        pushedPhaseClip = true;
                    } else if (style.vertical && after
                               && !(useUtopiaTransition ? charWipeComplete(charIndex) : mainWipeComplete)) {
                        if (useUtopiaTransition) {
                            const auto [animatedBounds, animatedEdge]
                                = utopiaCharWipe(charIndex);
                            const float pad = std::max(
                                charStyle.strokeWidth + charStyle.stroke2Width,
                                2.0f
                            ) + 4.0f;
                            D2D1_RECT_F shiftedBounds = animatedBounds;
                            shiftedBounds.left -= shadowX;
                            shiftedBounds.right -= shadowX;
                            shiftedBounds.top -= shadowY;
                            shiftedBounds.bottom -= shadowY;
                            const float shiftedEdge = animatedEdge
                                - (style.vertical ? shadowY : shadowX);
                            pushAxisAlignedClip(
                                directionalWipeClip(
                                    shiftedBounds, shiftedEdge, pad, true
                                ),
                                D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                            );
                            pushedPhaseClip = true;
                        } else {
                            pushAxisAlignedClip(
                                style.vertical
                                    ? D2D1::RectF(
                                        afterClip.left,
                                        afterClip.top - charShadowOffsetY,
                                        afterClip.right,
                                        afterClip.bottom - charShadowOffsetY
                                    )
                                    : D2D1::RectF(
                                        afterClip.left - charShadowOffsetX,
                                        afterClip.top,
                                        afterClip.right - charShadowOffsetX,
                                        afterClip.bottom
                                    ),
                                D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                            );
                            pushedPhaseClip = true;
                        }
                    }
                    ID2D1Geometry *animatedOuter = charStyle.stroke2Width > 0.0f
                        ? stroke2GeometryAt(charIndex)
                        : strokeGeometryAt(charIndex);
                    drawShadowSilhouette(
                        geometry, animatedOuter, brush.Get(),
                        charStyle.strokeWidth, charStyle.stroke2Width,
                        charTransformedAt(charIndex)
                    );
                    if (pushedPhaseClip) {
                        context->PopAxisAlignedClip();
                    }
                }
            } else if (style.decorationKindForState(after) == "shadow"
                       && (style.shadowOffsetXForState(after) != 0.0f
                           || style.shadowOffsetYForState(after) != 0.0f)) {
                const float shadowOffsetX =
                    style.shadowOffsetXForState(after);
                const float shadowOffsetY =
                    style.shadowOffsetYForState(after);
                Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrushAt(
                    after ? style.afterDecorPaint : style.beforeDecorPaint,
                    mainPaintBounds(
                        after ? style.afterDecorPaint : style.beforeDecorPaint,
                        -1
                    ),
                    after ? style.afterDecor : style.beforeDecor,
                    shadowOffsetX,
                    shadowOffsetY
                );
                context->SetTransform(withViewport(
                    D2D1::Matrix3x2F::Translation(
                        dx + shadowOffsetX,
                        dy + shadowOffsetY
                    )
                ));
                const bool pushedAfterClip = after && !mainWipeComplete;
                if (pushedAfterClip) {
                    pushAxisAlignedClip(
                        style.vertical
                            ? D2D1::RectF(
                                afterClip.left,
                                afterClip.top - shadowOffsetY,
                                afterClip.right,
                                afterClip.bottom - shadowOffsetY
                            )
                            : D2D1::RectF(
                                afterClip.left - shadowOffsetX,
                                afterClip.top,
                                afterClip.right - shadowOffsetX,
                                afterClip.bottom
                            ),
                        D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                    );
                }
                for (const auto &geometry : line->geometries) {
                    drawShadowSilhouette(
                        geometry.Get(), nullptr, brush.Get(),
                        style.strokeWidth, style.stroke2Width, false
                    );
                }
                if (pushedAfterClip) {
                    context->PopAxisAlignedClip();
                }
            }
            if (pushedBeforeShadowClip) {
                context->PopAxisAlignedClip();
            }
            context->SetTransform(withViewport(D2D1::Matrix3x2F::Translation(dx, dy)));
        };
        drawLineShadowPhase(false);
        if (!style.vertical || hasAfterWipe) {
            drawLineShadowPhase(true);
        }

        for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
            const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
            const TextStyle &rubyStyle = rubyStyleFor(ruby.styleIndex);
            if (rubyStyle.rubyDecorationKindForState(false) != "shadow"
                && rubyStyle.rubyDecorationKindForState(true) != "shadow") {
                continue;
            }
            const float edge = rubyWipeEdgeAt(ruby);
            const bool complete = rubyWipeComplete(ruby);
            auto drawRubyShadowPhase = [&](bool after) {
                if (rubyStyle.rubyDecorationKindForState(after) != "shadow") {
                    return;
                }
                const float shadowOffsetX =
                    rubyStyle.rubyShadowOffsetXForState(after);
                const float shadowOffsetY =
                    rubyStyle.rubyShadowOffsetYForState(after);
                if (shadowOffsetX == 0.0f && shadowOffsetY == 0.0f) {
                    return;
                }
                const bool beforeOnlyShadow =
                    rubyStyle.rubyDecorationKindForState(false) == "shadow"
                    && rubyStyle.rubyDecorationKindForState(true) != "shadow";
                bool pushedBeforeShadowClip = false;
                if (style.vertical && !after && beforeOnlyShadow) {
                    // 注音走字前阴影只在未唱侧可见，避免垫到已唱侧。
                    if (complete) {
                        return;
                    }
                    const float pad = std::max(
                        rubyStyle.rubyStrokeWidth
                            + rubyStyle.rubyStroke2Width,
                        2.0f
                    ) + 4.0f;
                    pushAxisAlignedClip(
                        directionalWipeClip(
                            ruby.bounds, edge, pad, false
                        ),
                        D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                    );
                    pushedBeforeShadowClip = true;
                }
                Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrushAt(
                    after
                        ? rubyStyle.rubyAfterDecorPaint
                        : rubyStyle.rubyBeforeDecorPaint,
                    rubyPaintBounds(
                        after
                            ? rubyStyle.rubyAfterDecorPaint
                            : rubyStyle.rubyBeforeDecorPaint,
                        ruby.fillBounds,
                        ruby.horizontalFillBounds
                    ),
                    after ? rubyStyle.rubyAfterDecor : rubyStyle.rubyBeforeDecor,
                    shadowOffsetX,
                    shadowOffsetY
                );
                const bool pushedStaticClip = style.vertical && after
                    && !useUtopiaTransition
                    && !complete;
                if (pushedStaticClip) {
                    const float pad = std::max(
                        rubyStyle.rubyStrokeWidth + rubyStyle.rubyStroke2Width,
                        2.0f
                    ) + 4.0f;
                    pushAxisAlignedClip(
                        style.vertical
                            ? D2D1::RectF(
                                ruby.bounds.left - pad,
                                ruby.bounds.top - pad - shadowOffsetY,
                                ruby.bounds.right + pad,
                                edge - shadowOffsetY
                            )
                            : (rtl
                                ? D2D1::RectF(
                                    edge - shadowOffsetX,
                                    fullWipeClipTop,
                                    ruby.bounds.right + pad
                                        - shadowOffsetX,
                                    fullWipeClipBottom
                                )
                                : D2D1::RectF(
                                    ruby.bounds.left - pad
                                        - shadowOffsetX,
                                    fullWipeClipTop,
                                    edge - shadowOffsetX,
                                    fullWipeClipBottom
                                )),
                        D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                    );
                }
                for (std::size_t geometryIndex = 0;
                     geometryIndex < ruby.geometries.size(); ++geometryIndex) {
                    ID2D1Geometry *geometry = rubyGeometryAt(
                        rubyIndex, geometryIndex
                    );
                    if (geometry == nullptr) {
                        continue;
                    }
                    const CharacterAnimationState animationState =
                        rubyUnitAnimationAt(ruby, geometryIndex);
                    N3WipePhase shadowPhase = N3WipePhase::Wiping;
                    if (!style.vertical) {
                        if (geometryIndex >= ruby.chars.size()) continue;
                        shadowPhase = horizontalShadowPhase(ruby.chars[geometryIndex], animationState.utopiaExit);
                        if (shadowPhase == (after ? N3WipePhase::Before : N3WipePhase::After)) continue;
                    }
                    brush->SetOpacity(globalOpacity * animationState.opacity);
                    const float shadowX = animationState.transformed
                        ? shadowOffsetX * animationState.matrix._11
                            + shadowOffsetY * animationState.matrix._21
                        : shadowOffsetX;
                    const float shadowY = animationState.transformed
                        ? shadowOffsetX * animationState.matrix._12
                            + shadowOffsetY * animationState.matrix._22
                        : shadowOffsetY;
                    context->SetTransform(withViewport(
                        D2D1::Matrix3x2F::Translation(
                            dx + shadowX, dy + shadowY
                        )
                    ));
                    bool pushedUnitClip = false;
                    if (!style.vertical && shadowPhase == N3WipePhase::Wiping) {
                        const float unitEdge = useUtopiaTransition
                            ? utopiaRubyUnitWipe(ruby, rubyIndex, geometryIndex, rubyStyle).second
                            : wipeCoordinateAt(ruby.chars[geometryIndex]);
                        pushHorizontalShadowClip(unitEdge, after);
                        pushedUnitClip = true;
                    } else if (style.vertical && after && useUtopiaTransition) {
                        // Same unit-phase gate as the ruby body: a
                        // not-yet-started unit skips its after shadow, a
                        // wiping unit clips at the shifted front.
                        const N3WipePhase phase = rubyUnitWipePhaseAt(
                            ruby, geometryIndex
                        );
                        if (phase == N3WipePhase::Before) {
                            continue;
                        }
                        if (phase == N3WipePhase::Wiping) {
                            const auto [animatedBounds, animatedEdge] =
                                utopiaRubyUnitWipe(
                                    ruby, rubyIndex, geometryIndex, rubyStyle
                                );
                            const float pad = std::max(
                                rubyStyle.rubyStrokeWidth
                                    + rubyStyle.rubyStroke2Width,
                                2.0f
                            ) + 4.0f;
                            D2D1_RECT_F shiftedBounds = animatedBounds;
                            shiftedBounds.left -= shadowX;
                            shiftedBounds.right -= shadowX;
                            shiftedBounds.top -= shadowY;
                            shiftedBounds.bottom -= shadowY;
                            const float shiftedEdge = animatedEdge
                                - (style.vertical ? shadowY : shadowX);
                            pushAxisAlignedClip(
                                directionalWipeClip(
                                    shiftedBounds, shiftedEdge, pad, true
                                ),
                                D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                            );
                            pushedUnitClip = true;
                        }
                    }
                    ID2D1Geometry *animatedOuter = rubyStyle.rubyStroke2Width > 0.0f
                        ? rubyStroke2GeometryAt(rubyIndex, geometryIndex)
                        : rubyStrokeGeometryAt(rubyIndex, geometryIndex);
                    drawShadowSilhouette(
                        geometry, animatedOuter, brush.Get(),
                        rubyStyle.rubyStrokeWidth,
                        rubyStyle.rubyStroke2Width,
                        rubyUnitTransformed(ruby, geometryIndex)
                    );
                    if (pushedUnitClip) {
                        context->PopAxisAlignedClip();
                    }
                }
                if (pushedStaticClip) {
                    context->PopAxisAlignedClip();
                }
                if (pushedBeforeShadowClip) {
                    context->PopAxisAlignedClip();
                }
            };
            drawRubyShadowPhase(false);
            if (!style.vertical || rubyPhaseVisible(ruby, edge, true)) {
                drawRubyShadowPhase(true);
            }
        }
        context->SetTransform(withViewport(D2D1::Matrix3x2F::Translation(dx, dy)));

        // Recolour the same geometry/realization used by the body so that
        // the scan-line cannot expose a different outline at VF intersections.
        const auto drawMainGlyphLayer = [&](std::size_t charIndex, int layer,
                                             ID2D1Brush *brush) {
            // Opacity changes the brush, never the stroke silhouette.
            constexpr bool protect = true;
            const Impl::CachedChar &ch = line->chars[charIndex];
            ID2D1Geometry *geometry = charGeometryAt(charIndex);
            const TextStyle &charStyle = ch.styleIndex >= 0
                && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                : style;
            // Only glyphs whose matrix is non-identity need the pre-expanded
            // stroke geometry.  Treating the whole Utopia line as animated
            // makes every settled glyph fill a complex widened path on every
            // frame, which is dramatically slower than Direct2D's native
            // DrawGeometry stroke on long real-world lines.
            const bool animated = charTransformedAt(charIndex);
            // 放大矩阵下的矢量字形描边回落原路径直描（2026-10 用户实测
            // 锯齿）：utopia 过冲（1.15/1.3×）与逐字放大 zoom_pulse
            // （可配置 1.00~2.00×，默认 1.25×）都经逐字动画矩阵放大——
            // 此时预展开轮廓的多边形
            // 逼近被放大暴露，DrawGeometry 原路径直描按设备精度展开、
            // 基线已证平滑。非放大态保留轮廓填充（亚毫秒）。行列式 =
            // 面积缩放因子，统一覆盖旋转/非均匀缩放。
            bool magnified = false;
            if (animated) {
                const D2D1_MATRIX_3X2_F &anim =
                    characterAnimationAt(charIndex).matrix;
                magnified = std::abs(
                    anim._11 * anim._22 - anim._12 * anim._21
                ) > 1.02f;
            }
            // 存在即用 + 整体门控（2026-10 用户二次确认后修订）：usage
            // 不设宽度门，且 realization 只在 prewarmComplete 后启用
            // （见 realizationReady）——旧口径下预热窗口内存在 ±4 alpha
            // 的基元差（原路径 vs 网格逐字符切换），多 worker 各自预热
            // 进度不同时显形为描边/主文字层逐帧跳动；门控后窗口内一律
            // 原路径，窗口外一律网格。仅动画字走动态几何。
            const bool realizationEligible = !animated;
            if (layer == 0) {
                if (charStyle.stroke2Width <= 0.0f) {
                    return;
                }
                ID2D1Geometry *animatedStroke2 = stroke2GeometryAt(charIndex);
                if (ch.stroke2Outline && animatedStroke2) {
                    fillStrokeWithRealization(ch.stroke2Realization.Get(),
                        animatedStroke2, brush, true,
                        ch.stroke2RealizationTransform, realizationEligible);
                    return;
                }

                // 有预展开轮廓（矢量字形）且未放大时优先填充（亚毫秒），
                // 没有或放大态才对原路径逐帧 DrawGeometry（密集 SVG
                // ~4ms/帧；放大时是设备精度兜底，见 magnified 注释）。
                if (animated && !magnified && animatedStroke2 != nullptr) {
                    fillCountedStroke(animatedStroke2, brush, true);
                } else if (animated && impl_->dynamicDirectStrokeEnabled) {
                    drawCountedStroke(
                        geometry, brush,
                        std::max(0.0f, charStyle.strokeWidth)
                            + charStyle.stroke2Width,
                        true
                    );
                } else if (!animated && ch.stroke2Outline != nullptr
                           && animatedStroke2 != nullptr) {
                    // Static vector strokes must use the same expanded outline
                    // before and after baking, including its positioned geometry.
                    fillStrokeWithRealization(
                        ch.stroke2Realization.Get(), animatedStroke2, brush, true,
                        ch.stroke2RealizationTransform, realizationEligible
                    );
                } else {
                    strokeWithRealization(
                        ch.stroke2Realization.Get(), geometry, brush,
                        std::max(0.0f, charStyle.strokeWidth)
                            + charStyle.stroke2Width,
                        true,
                        ch.stroke2RealizationTransform,
                        realizationEligible
                    );
                }
                return;
            }
            if (layer == 1) {
                if (charStyle.strokeWidth <= 0.0f) {
                    return;
                }
                ID2D1Geometry *protectedGeometry = protectedGeometryAt(charIndex);
                ID2D1Geometry *animatedStroke = strokeGeometryAt(charIndex);
                if (animated && !protect && !magnified
                    && animatedStroke != nullptr) {
                    fillCountedStroke(animatedStroke, brush, false);
                } else if (animated && !protect
                    && impl_->dynamicDirectStrokeEnabled) {
                    drawCountedStroke(
                        geometry, brush, charStyle.strokeWidth, false
                    );
                } else if (protect && protectedGeometry != nullptr) {
                    if (animated) {
                        fillCountedStroke(protectedGeometry, brush, false);
                    } else {
                        fillStrokeWithRealization(
                            ch.protectedStrokeRealization.Get(),
                            protectedGeometry, brush, false,
                            ch.protectedStrokeRealizationTransform,
                            realizationEligible
                        );
                    }
                } else if (!animated && ch.strokeOutline != nullptr
                           && animatedStroke != nullptr) {
                    fillStrokeWithRealization(
                        ch.strokeRealization.Get(), animatedStroke, brush, false,
                        ch.strokeRealizationTransform, realizationEligible
                    );
                } else {
                    strokeWithRealization(
                        ch.strokeRealization.Get(), geometry, brush,
                        charStyle.strokeWidth, false,
                        ch.strokeRealizationTransform, realizationEligible
                    );
                }
                return;
            }
            fillWithRealization(
                ch.fillRealization.Get(), geometry, brush,
                ch.fillRealizationTransform, realizationEligible
            );
        };

        // Route every line through the per-character N3 phase ordering. The
        // retired line-box "legacy stack" drew both colour states of the
        // whole line through one clip rect; its resting front could never
        // simultaneously clear the finished character's stroke2 ring and
        // spare the next character's own ring (the two painted extents can
        // touch or overlap), so each decoration needed another special case.
        // The phase path never paints a not-yet-started character's after
        // side at all, which removes the invariant conflict and matches the
        // Painter's per-glyph clip bands.
        {
        // All three N3 layers share this character classification and clip.
        const auto pushMainWipeClip = [&](std::size_t charIndex, bool after) {
            const Impl::CachedChar &ch = line->chars[charIndex];
            const TextStyle &charStyle = ch.styleIndex >= 0
                && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                : style;
            float edge = delegatedWipeCoordinateAt(line->chars, charIndex);
            D2D1_RECT_F bounds = line->bounds;
            if (ch.bitmapGuide.has_value()) {
                bounds = ch.bitmapRect;
                const float imageHeight = std::max(
                    ch.bitmapRect.bottom - ch.bitmapRect.top, 0.0f
                );
                const float bottomOffset = std::abs(
                    ch.bitmapGuide->marginBottom
                        * std::max(scene.layoutReferenceScale, 0.01f)
                );
                // A bitmap shifted by at least its own height has visually
                // left the row, but it still belongs to this source line.
                // Keep the offset bitmap rect for clipping and reuse the
                // owning line's main wipe front instead of the collapsed
                // zero-width character interval.
                if (imageHeight > 0.0f && bottomOffset >= imageHeight) {
                    edge = wipeEdge;
                }
            } else if (useUtopiaTransition || charTransformedAt(charIndex)) {
                const auto animated = utopiaCharWipe(charIndex);
                bounds = animated.first;
                edge = animated.second;
            }
            const float pad = std::max(
                charStyle.strokeWidth + charStyle.stroke2Width, 2.0f
            ) + 4.0f;
            // Complementary antialiased half-plane clips each keep only their
            // own partial coverage, so the pixel straddling the front is drawn
            // by both passes with ~50% alpha each and ends up at ~75% --
            // identical before/after colours expose it as a dark hairline that
            // travels with the wipe. Snap the split to physical pixels instead
            // (the Painter and the scanline band do the same); the front is
            // then partitioned exactly once for axis-aligned viewport
            // transforms and translucent colours no longer composite twice.
            // A rotated world viewport still clips to axis-aligned bounds
            // (pre-existing PushAxisAlignedClip limitation, not this split).
            pushAxisAlignedClip(
                directionalWipeClip(bounds, edge, pad, after),
                D2D1_ANTIALIAS_MODE_ALIASED
            );
        };
        const auto drawMainLayerPart = [&](std::size_t charIndex,
                                           bool after, int layer,
                                           bool wipeClipped) {
            const Impl::CachedChar &ch = line->chars[charIndex];
            if (ch.bitmapGuide.has_value()) {
                if (layer == 2) {
                    drawBitmapGuidePart(charIndex, after, wipeClipped);
                }
                return;
            }
            ID2D1Geometry *geometry = charGeometryAt(charIndex);
            if (geometry == nullptr) {
                return;
            }
            const TextStyle &charStyle = ch.styleIndex >= 0
                && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                : style;
            const PaintStyle &paint = layer == 0
                ? (after ? charStyle.afterStroke2Paint : charStyle.beforeStroke2Paint)
                : (layer == 1
                    ? (after ? charStyle.afterStrokePaint : charStyle.beforeStrokePaint)
                    : (after ? charStyle.afterFillPaint : charStyle.beforeFillPaint));
            const RgbaColor &color = layer == 0
                ? (after ? charStyle.afterStroke2 : charStyle.beforeStroke2)
                : (layer == 1
                    ? (after ? charStyle.afterStroke : charStyle.beforeStroke)
                    : (after ? charStyle.afterFill : charStyle.beforeFill));
            // The common (non-role) Utopia path used to recreate one D2D
            // brush for every character and every visual layer.  A long line
            // therefore allocated dozens of COM brush objects per frame even
            // though all characters share the six line-level brushes above.
            // Reuse those brushes; role-specific brushes still retain their
            // own paint definition and are handled by the fallback below.
            Microsoft::WRL::ComPtr<ID2D1Brush> ownedBrush;
            ID2D1Brush *brush = nullptr;
            if (ch.styleIndex < 0) {
                brush = layer == 0
                    ? (after ? afterStroke2.Get() : beforeStroke2.Get())
                    : (layer == 1
                        ? (after ? afterStroke.Get() : beforeStroke.Get())
                        : (after ? afterFill.Get() : beforeFill.Get()));
            } else {
                ownedBrush = paintBrush(
                    paint, mainPaintBounds(paint, ch.styleIndex), color
                );
                brush = ownedBrush.Get();
            }
            brush->SetOpacity(globalOpacity * characterOpacityAt(charIndex));
            drawMainGlyphLayer(
                charIndex, layer, brush);
        };
        const auto drawMainLayer = [&](int layer) {
            const auto drawPhasePart = [&](std::size_t charIndex,
                                           N3WipePhase phase) {
                if (layer == 2 && bitmapGuideNoWipe(line->chars[charIndex])) {
                    drawMainLayerPart(charIndex, false, layer, false);
                    return;
                }
                if (phase != N3WipePhase::Wiping) {
                    drawMainLayerPart(
                        charIndex, phase == N3WipePhase::After, layer, false
                    );
                    return;
                }
                pushMainWipeClip(charIndex, false);
                drawMainLayerPart(charIndex, false, layer, true);
                context->PopAxisAlignedClip();
                pushMainWipeClip(charIndex, true);
                drawMainLayerPart(charIndex, true, layer, true);
                context->PopAxisAlignedClip();
            };
            for (std::size_t reverse = line->chars.size(); reverse > 0; --reverse) {
                const std::size_t index = reverse - 1;
                if (wipePhaseAt(line->chars, index) == N3WipePhase::Before) {
                    drawPhasePart(index, N3WipePhase::Before);
                }
            }
            for (std::size_t index = 0; index < line->chars.size(); ++index) {
                if (wipePhaseAt(line->chars, index) == N3WipePhase::After) {
                    drawPhasePart(index, N3WipePhase::After);
                }
            }
            for (std::size_t index = 0; index < line->chars.size(); ++index) {
                if (wipePhaseAt(line->chars, index) == N3WipePhase::Wiping) {
                    drawPhasePart(index, N3WipePhase::Wiping);
                }
            }
        };
        // N3 performs phase ordering independently for edge2, edge and body.
        drawMainLayer(0);
        drawMainLayer(1);
        drawMainLayer(2);
        }

        // Scan-line sweep on the main text, kept strictly inside the glyph
        // geometry. Plain-wipe lines go through the adjustment-layer composite
        // (continuous feather crossfade, same contract as the Painter);
        // utopia lines keep the per-slice overlay -- a line-level mask cannot
        // follow each glyph's transformed front.
        if (scanlineActive && !scanlineStripSuppressed && scanlineAlpha > 0.0f
            ) {
            if (scanlineMainGlow.blur != nullptr) {
                drawScanlineGlowLayer(scanlineMainGlow);
            }
            context->SetTransform(realizationBaseTransform);
            sharedInstanceTransformActive = false;
            const float scanlineSolidPad = std::max(style.strokeWidth, 0.0f)
                + std::max(style.stroke2Width, 0.0f) + 4.0f;
            const auto drawMainSlices = [&]() {
                for (std::size_t charIndex = 0; charIndex < line->chars.size(); ++charIndex) {
                    const auto band = scanlineCharBand(charIndex);
                    ID2D1Geometry *geometry = charGeometryAt(charIndex);
                    if (!band.has_value() || geometry == nullptr) {
                        continue;
                    }
                    const Impl::CachedChar &ch = line->chars[charIndex];
                    if (!rectsOverlap(
                            band->first,
                            expandedRect(
                                D2D1::RectF(ch.left, ch.top, ch.right, ch.bottom),
                                scanlineSolidPad
                            )
                        )) {
                        continue;
                    }
                    const TextStyle &charStyle = ch.styleIndex >= 0
                        && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                        ? scene.charStyles[static_cast<std::size_t>(ch.styleIndex)]
                        : style;
                    const auto featherSlices = scanlineFeatherSlices(band->second);
                    for (bool after : {false, true}) {
                        const bool sourceAfter = scanlineFollows
                            ? scanlineFollowAfter
                            : after;
                        for (int layer = 0; layer < 3; ++layer) {
                            const PaintStyle &sourcePaint = layer == 0
                                ? (sourceAfter ? charStyle.afterStroke2Paint : charStyle.beforeStroke2Paint)
                                : (layer == 1
                                    ? (sourceAfter ? charStyle.afterStrokePaint : charStyle.beforeStrokePaint)
                                    : (sourceAfter ? charStyle.afterFillPaint : charStyle.beforeFillPaint));
                            const RgbaColor &sourceColor = layer == 0
                                ? (sourceAfter ? charStyle.afterStroke2 : charStyle.beforeStroke2)
                                : (layer == 1
                                    ? (sourceAfter ? charStyle.afterStroke : charStyle.beforeStroke)
                                    : (sourceAfter ? charStyle.afterFill : charStyle.beforeFill));
                            if ((layer == 0 && charStyle.stroke2Width <= 0.0f)
                                || (layer == 1 && charStyle.strokeWidth <= 0.0f)) {
                                continue;
                            }
                            const PaintStyle paint = scanlinePaintFor(sourcePaint);
                            const RgbaColor color = scanlineColorFor(sourceColor);
                            Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrush(
                                paint, mainPaintBounds(paint, ch.styleIndex), color
                            );
                            for (const auto &[sliceRect, sliceAlpha] : featherSlices) {
                                brush->SetOpacity(
                                    globalOpacity * characterOpacityAt(charIndex)
                                        * scanlineAlpha * sliceAlpha
                                );
                                pushAxisAlignedClip(
                                    sliceRect, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                                );
                                // The scanline repaint is a two-state split on
                                // top of the body; partition it at physical
                                // pixels too, or a uniform highlight loses
                                // 25% alpha on the front column (Utopia and
                                // ruby slice paths).
                                pushScanlineStateClipMode(
                                    band->second, after,
                                    D2D1_ANTIALIAS_MODE_ALIASED
                                );
                                drawMainGlyphLayer(
                                    charIndex, layer, brush.Get());
                                context->PopAxisAlignedClip();
                                context->PopAxisAlignedClip();
                            }
                        }
                    }
                }
            };
            if (useUtopiaTransition) {
                drawMainSlices();
            } else {
                // The repaint is opaque inside a dithered-mask D2D layer;
                // the mask owns the band falloff (no per-slice alpha).
                const float bandLeft = wipeEdge - scanlineHalfWidth;
                const float bandRight = wipeEdge + scanlineHalfWidth;
                const D2D1_RECT_F maskRect = D2D1::RectF(
                    bandLeft - scanlineSolidPad,
                    line->bounds.top - scanlineSolidPad,
                    bandRight + scanlineSolidPad,
                    line->bounds.bottom + scanlineSolidPad
                );
                Microsoft::WRL::ComPtr<ID2D1BitmapBrush> maskBrush =
                    scanlineMaskBrush(maskRect, wipeEdge);
                const D2D1_LAYER_PARAMETERS layerParams = {
                    maskRect,
                    nullptr,
                    D2D1_ANTIALIAS_MODE_PER_PRIMITIVE,
                    D2D1::Matrix3x2F::Identity(),
                    1.0f,
                    maskBrush.Get(),
                    D2D1_LAYER_OPTIONS_NONE,
                };
                context->PushLayer(&layerParams, nullptr);
                [&]() {
                        for (std::size_t charIndex = 0;
                             charIndex < line->chars.size(); ++charIndex) {
                            const auto band = scanlineCharBand(charIndex);
                            ID2D1Geometry *geometry = charGeometryAt(charIndex);
                            if (!band.has_value() || geometry == nullptr) {
                                continue;
                            }
                            const Impl::CachedChar &ch = line->chars[charIndex];
                            if (!rectsOverlap(
                                    band->first,
                                    expandedRect(
                                        D2D1::RectF(
                                            ch.left, ch.top, ch.right, ch.bottom
                                        ),
                                        scanlineSolidPad
                                    )
                                )) {
                                continue;
                            }
                            const TextStyle &charStyle = ch.styleIndex >= 0
                                && ch.styleIndex
                                    < static_cast<int>(scene.charStyles.size())
                                ? scene.charStyles[
                                      static_cast<std::size_t>(ch.styleIndex)
                                  ]
                                : style;
                            // Solid/follow/role repaint one uniform colour:
                            // draw it once with no front split -- two
                            // complementary antialiased half-plane clips
                            // seam at the front (25% coverage loss) and on a
                            // flat band that seam reads as a hard line.
                            // Brighten keeps both halves (different colours)
                            // with the clips overlapping the front by 1 px so
                            // the later half repaints the earlier half's
                            // antialiased edge away.
                            const bool scanlineUniform = !scanlineBrighten;
                            for (int pass = 0; pass < (scanlineUniform ? 1 : 2);
                                 ++pass) {
                                const bool after = pass == 1;
                                const bool sourceAfter = scanlineFollows
                                    ? scanlineFollowAfter
                                    : after;
                                for (int layer = 0; layer < 3; ++layer) {
                                    const PaintStyle &sourcePaint = layer == 0
                                        ? (sourceAfter
                                               ? charStyle.afterStroke2Paint
                                               : charStyle.beforeStroke2Paint)
                                        : (layer == 1
                                              ? (sourceAfter
                                                     ? charStyle.afterStrokePaint
                                                     : charStyle.beforeStrokePaint)
                                              : (sourceAfter
                                                     ? charStyle.afterFillPaint
                                                     : charStyle.beforeFillPaint));
                                    const RgbaColor &sourceColor = layer == 0
                                        ? (sourceAfter
                                               ? charStyle.afterStroke2
                                               : charStyle.beforeStroke2)
                                        : (layer == 1
                                              ? (sourceAfter
                                                     ? charStyle.afterStroke
                                                     : charStyle.beforeStroke)
                                              : (sourceAfter
                                                     ? charStyle.afterFill
                                                     : charStyle.beforeFill));
                                    if ((layer == 0
                                            && charStyle.stroke2Width <= 0.0f)
                                        || (layer == 1
                                            && charStyle.strokeWidth <= 0.0f)) {
                                        continue;
                                    }
                                    const PaintStyle paint =
                                        scanlinePaintFor(sourcePaint);
                                    const RgbaColor color =
                                        scanlineColorFor(sourceColor);
                                    Microsoft::WRL::ComPtr<ID2D1Brush> brush =
                                        paintBrush(
                                            paint,
                                            mainPaintBounds(paint, ch.styleIndex),
                                            color
                                        );
                                    brush->SetOpacity(
                                        globalOpacity
                                            * characterOpacityAt(charIndex)
                                            * scanlineAlpha
                                    );
                                    pushAxisAlignedClip(
                                        band->first,
                                        D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                                    );
                                    if (!scanlineUniform) {
                                        pushScanlineStateClip(
                                            band->second
                                                - (after ? 1.0f : -1.0f),
                                            after
                                        );
                                    }
                                    drawMainGlyphLayer(
                                        charIndex, layer, brush.Get());
                                    if (!scanlineUniform) {
                                        context->PopAxisAlignedClip();
                                    }
                                    context->PopAxisAlignedClip();
                                }
                            }
                        }
                }();
                context->PopLayer();
            }
        }
        // 扫字线形态（烈焰棒/水泡）：独立形态替换普通高亮带。烈焰棒在
        // 锋面处画一根发光火棒 + 火舌；水泡从锋面底部发射镂空粒子。
        // 颜色沿用扫字线颜色方案（复用配色方案/跟随字体/提亮/单独颜色）。
        // 烈焰棒/水泡在文字与注音全部画完后再补画，避免被 ruby 盖住。
        const auto drawScanlineShapes = [&]() {
        if (scanlineActive && style.scanlineShape != "band") {
            const bool isFlame = style.scanlineShape == "flame";
            const auto paintSolidColor = [](const PaintStyle &paint) {
                if ((paint.mode == "gradient_horizontal"
                     || paint.mode == "gradient_vertical"
                     || paint.mode == "split_vertical")
                    && !paint.stops.empty()) {
                    std::uint64_t red = 0;
                    std::uint64_t green = 0;
                    std::uint64_t blue = 0;
                    for (const PaintStop &stop : paint.stops) {
                        red += stop.color.red;
                        green += stop.color.green;
                        blue += stop.color.blue;
                    }
                    const auto count = static_cast<std::uint64_t>(
                        paint.stops.size()
                    );
                    return RgbaColor{
                        static_cast<std::uint8_t>(red / count),
                        static_cast<std::uint8_t>(green / count),
                        static_cast<std::uint8_t>(blue / count),
                        255
                    };
                }
                return paint.color;
            };
            const auto sampleFillColor = [](const PaintStyle *fill,
                                            float xNorm,
                                            float yNorm,
                                            const RgbaColor &fallback) {
                if (fill == nullptr
                    || (fill->mode != "gradient_horizontal"
                        && fill->mode != "gradient_vertical"
                        && fill->mode != "split_vertical")
                    || fill->stops.size() < 2) {
                    return fallback;
                }
                const float coord = std::clamp(
                    fill->mode == "gradient_horizontal" ? xNorm : yNorm,
                    0.0f,
                    1.0f
                );
                const PaintStop *left = &fill->stops.front();
                const PaintStop *right = &fill->stops.back();
                for (const PaintStop &stop : fill->stops) {
                    if (stop.position <= coord) {
                        left = &stop;
                    }
                }
                for (auto it = fill->stops.rbegin(); it != fill->stops.rend(); ++it) {
                    if (it->position >= coord) {
                        right = &*it;
                    }
                }
                if (fill->mode == "split_vertical" || right->position <= left->position) {
                    return left->color;
                }
                const float mix = (coord - left->position)
                    / (right->position - left->position);
                const auto channel = [&](std::uint8_t a, std::uint8_t b) {
                    return static_cast<std::uint8_t>(std::lround(
                        static_cast<float>(a) * (1.0f - mix)
                        + static_cast<float>(b) * mix
                    ));
                };
                return RgbaColor{
                    channel(left->color.red, right->color.red),
                    channel(left->color.green, right->color.green),
                    channel(left->color.blue, right->color.blue),
                    255
                };
            };
            RgbaColor baseColor = style.scanlineColor;
            const TextStyle *edgeStyle = &style;
            int charStartMs = tMs;
            int charEndMs = tMs;
            bool charFound = false;
            for (const auto &ch : line->chars) {
                if (wipeEdge >= ch.left && wipeEdge <= ch.right) {
                    if (ch.styleIndex >= 0
                        && ch.styleIndex
                            < static_cast<int>(scene.charStyles.size())) {
                        edgeStyle = &scene.charStyles[
                            static_cast<std::size_t>(ch.styleIndex)
                        ];
                    }
                    charStartMs = ch.startMs;
                    charEndMs = ch.endMs;
                    charFound = true;
                    break;
                }
            }
            if (!charFound && !line->chars.empty()) {
                // 字符间空隙沿用上一字/下一字的角色样式，避免配色跳到行样式。
                const Impl::CachedChar *nearest = nullptr;
                for (const auto &ch : line->chars) {
                    if (ch.endMs <= tMs) {
                        nearest = &ch;
                    }
                }
                if (nearest == nullptr) {
                    nearest = &line->chars.front();
                }
                if (nearest->styleIndex >= 0
                    && nearest->styleIndex
                        < static_cast<int>(scene.charStyles.size())) {
                    edgeStyle = &scene.charStyles[
                        static_cast<std::size_t>(nearest->styleIndex)
                    ];
                }
            }
            if (style.scanlineMode == "role") {
                baseColor = style.scanlineRolePaint.color;
            } else if (style.scanlineMode == "follow_before") {
                baseColor = brightenHsvValue(
                    paintSolidColor(edgeStyle->beforeFillPaint),
                    style.scanlineBrightness
                );
            } else if (style.scanlineMode == "follow_after"
                       || style.scanlineMode == "brighten") {
                baseColor = brightenHsvValue(
                    paintSolidColor(edgeStyle->afterFillPaint),
                    style.scanlineBrightness
                );
            }
            const PaintStyle *shapeFill = nullptr;
            if (style.scanlineMode == "role") {
                shapeFill = &style.scanlineRolePaint;
            } else if (style.scanlineMode == "follow_before") {
                shapeFill = &edgeStyle->beforeFillPaint;
            } else if (style.scanlineMode == "follow_after"
                       || style.scanlineMode == "brighten") {
                shapeFill = &edgeStyle->afterFillPaint;
            }
            const auto lighten = [](const RgbaColor &color, float amount) {
                const auto mix = [amount](std::uint8_t channel) {
                    const float unit = static_cast<float>(channel) / 255.0f;
                    return static_cast<std::uint8_t>(std::lround(
                        std::clamp(unit + (1.0f - unit) * amount, 0.0f, 1.0f)
                            * 255.0f
                    ));
                };
                return RgbaColor{
                    mix(color.red), mix(color.green), mix(color.blue),
                    color.alpha
                };
            };
            bool rolePalette = false;
            RgbaColor roleOuter{};
            RgbaColor roleInner{};
            if (style.scanlineMode == "role") {
                const std::string &fillMode = style.scanlineRolePaint.mode;
                if ((fillMode == "gradient_horizontal"
                     || fillMode == "gradient_vertical"
                     || fillMode == "split_vertical")
                    && style.scanlineRolePaint.stops.size() >= 2) {
                    const PaintStop *first = &style.scanlineRolePaint.stops[0];
                    const PaintStop *last = first;
                    for (const PaintStop &stop : style.scanlineRolePaint.stops) {
                        if (stop.position < first->position) {
                            first = &stop;
                        }
                        if (stop.position > last->position) {
                            last = &stop;
                        }
                    }
                    roleOuter = first->color;
                    roleInner = last->color;
                    rolePalette = true;
                }
            }
            RgbaColor outerColor = rolePalette ? roleOuter : baseColor;
            RgbaColor innerColor = rolePalette
                ? roleInner
                : lighten(baseColor, isFlame ? 0.40f : 0.55f);
            RgbaColor coreColor = rolePalette
                ? lighten(roleInner, 0.70f)
                : (isFlame
                    ? lighten(baseColor, 0.80f)
                    : RgbaColor{255, 255, 255, 255});
            if (!rolePalette && style.scanlineMode == "default") {
                if (isFlame) {
                    outerColor = RgbaColor{232, 58, 18, 255};
                    innerColor = RgbaColor{255, 176, 46, 255};
                    coreColor = RgbaColor{255, 241, 184, 255};
                } else {
                    outerColor = RgbaColor{143, 211, 255, 255};
                    innerColor = RgbaColor{242, 248, 255, 255};
                    coreColor = RgbaColor{255, 255, 255, 255};
                }
            }
            const float fontPx = std::max(edgeStyle->fontSize, 1.0f);
            const float lineHeight = std::max(
                line->bounds.bottom - line->bounds.top, 1.0f
            );
            const auto shapeSmoothStep = [](float value) {
                const float progress = std::clamp(value, 0.0f, 1.0f);
                return progress * progress * (3.0f - 2.0f * progress);
            };
            float shapeFade = 1.0f;
            int shapeStartMs = line->startMs;
            int shapeEndMs = line->endMs;
            if (!line->displayWindows.empty()) {
                shapeStartMs = line->displayWindows.front().startMs;
                shapeEndMs = line->displayWindows.front().endMs;
            }
            int lastCharEndMs = line->endMs;
            for (const auto &ch : line->chars) {
                lastCharEndMs = std::max(lastCharEndMs, ch.endMs);
            }
            if (shapeEndMs > shapeStartMs) {
                const float fadeIn = shapeSmoothStep(
                    (static_cast<float>(tMs) - shapeStartMs) / 160.0f
                );
                const int fadeOutStart = std::max(
                    lastCharEndMs, shapeEndMs - 220
                );
                float fadeOut = 1.0f;
                if (fadeOutStart < shapeEndMs
                    && tMs > fadeOutStart) {
                    fadeOut = shapeSmoothStep(
                        (shapeEndMs - static_cast<float>(tMs))
                            / static_cast<float>(
                                std::max(shapeEndMs - fadeOutStart, 1)
                            )
                    );
                }
                shapeFade = std::min(fadeIn, fadeOut);
            }
            const float shapeOpacity = std::clamp(
                globalOpacity * shapeFade, 0.0f, 1.0f
            );
            float rubyTop = 1.0e30f;
            for (const Impl::CachedRuby &ruby : line->rubies) {
                if (ruby.bounds.bottom > ruby.bounds.top) {
                    rubyTop = std::min(rubyTop, ruby.bounds.top);
                }
            }
            const float targetTop = rubyTop < 1.0e29f
                ? rubyTop - lineHeight * 0.18f
                : 0.0f;
            if (style.scanlineShape == "image") {
                // 自定义图片：素材由 configure 期 ensureScanlineImage 用 Qt
                // 解码（与 CPU 同解码器，含动图 WebP/GIF）；这里按轨道时间
                // 选帧、解析取色层级并绘制。装饰合成图纯 CPU 生成后直接
                // CreateBitmap 上传，可在 BeginDraw 会话内重建。竖排不生效
                // （与 CPU overlay 同口径）；图片层不参与逐字变换
                // （utopia/整字放大），行级直接落笔。
                const Impl::CachedScanlineImage &imageCache =
                    impl_->scanlineImage;
                if (imageCache.valid && !style.vertical) {
                    int frameIndex = 0;
                    if (imageCache.frames.size() > 1) {
                        int totalMs = 0;
                        for (int delay : imageCache.delaysMs) {
                            totalMs += delay;
                        }
                        if (totalMs > 0) {
                            int position = tMs % totalMs;
                            if (position < 0) {
                                position += totalMs;
                            }
                            int cumulative = 0;
                            for (std::size_t i = 0;
                                 i < imageCache.delaysMs.size(); ++i) {
                                cumulative += imageCache.delaysMs[i];
                                frameIndex = static_cast<int>(i);
                                if (position < cumulative) {
                                    break;
                                }
                            }
                        }
                    }
                    ID2D1Bitmap1 *bodyBitmap = imageCache.frames.empty()
                        ? imageCache.staticBitmap.Get()
                        : imageCache.frames[static_cast<std::size_t>(
                              frameIndex
                          )].Get();
                    const std::size_t sourceIndex =
                        static_cast<std::size_t>(
                            imageCache.frames.empty() ? 0 : frameIndex
                        );
                    const std::uint8_t *sourceFrame =
                        sourceIndex < imageCache.sourceFrames.size()
                        ? imageCache.sourceFrames[sourceIndex].data()
                        : nullptr;
                    const int sourceStride =
                        sourceIndex < imageCache.sourceStrides.size()
                        ? imageCache.sourceStrides[sourceIndex]
                        : 0;
                    const int sourceWidth =
                        bodyBitmap != nullptr
                        ? static_cast<int>(
                              bodyBitmap->GetPixelSize().width
                          )
                        : 0;
                    const int sourceHeight =
                        bodyBitmap != nullptr
                        ? static_cast<int>(
                              bodyBitmap->GetPixelSize().height
                          )
                        : 0;
                    if (bodyBitmap != nullptr && sourceFrame != nullptr
                        && sourceWidth > 0 && sourceHeight > 0) {
                        const float naturalW =
                            static_cast<float>(sourceWidth);
                        const float naturalH =
                            static_cast<float>(sourceHeight);
                        // 图片自然像素 × (画布高 / 1080)，与 CPU
                        // paint_scanline_image 的 canvas_scale 同口径（场景
                        // 像素 = 画布像素 × dpr）。
                        const float sceneScale = std::max(
                            static_cast<float>(impl_->scene.height) / 1080.0f
                                * std::max(style.scanlineImageScale, 0.1f),
                            0.01f
                        );
                        const float targetW = std::max(naturalW * sceneScale, 1.0f);
                        const float targetH = std::max(naturalH * sceneScale, 1.0f);
                        const float drawScale =
                            targetW / std::max(naturalW, 1.0f);
                        const float anchorX =
                            wipeEdge + style.scanlineImageOffsetX;
                        const float centerY = (
                            line->bounds.top + line->bounds.bottom
                        ) * 0.5f;
                        // 屏幕坐标 Y 轴向下：正值向下 = 加 Y
                        // （2026-10 用户复验后改回屏幕自然方向）。
                        const float anchorY =
                            centerY + style.scanlineImageOffsetY;
                        // 锚点量化（2 场景像素）：横向渐变的采样色随锋面
                        // 移动，量化后装饰缓存才不会逐帧重建。
                        const int quantX = static_cast<int>(
                            std::lround(anchorX * 0.5f)
                        );
                        const int quantY = static_cast<int>(
                            std::lround(anchorY * 0.5f)
                        );
                        const float sampledX =
                            static_cast<float>(quantX) * 2.0f;
                        const float sampledY =
                            static_cast<float>(quantY) * 2.0f;
                        const float lineSpanX = std::max(
                            line->bounds.right - line->bounds.left, 1.0f
                        );
                        const float anchorNormX = std::clamp(
                            (sampledX - line->bounds.left) / lineSpanX,
                            0.0f,
                            1.0f
                        );
                        const float anchorNormY = std::clamp(
                            (sampledY - line->bounds.top)
                                / std::max(lineHeight, 1.0f),
                            0.0f,
                            1.0f
                        );
                        // 各槽颜色：单独颜色/默认 = 扫字线单色（parser 对
                        // default 档已归一成 #FFFFFF）；跟随/提亮 = 锋面字符
                        // 配色态（HSV 提亮）；role = 来源「走字后-主文字」
                        // 填充（全槽统一）。渐变在锚点处按行跨度采样。
                        PaintStyle tintFill;
                        PaintStyle strokeFill;
                        PaintStyle stroke2Fill;
                        PaintStyle decorFill;
                        const PaintStyle *tintPtr = nullptr;
                        const PaintStyle *strokePtr = nullptr;
                        const PaintStyle *stroke2Ptr = nullptr;
                        const PaintStyle *decorPtr = nullptr;
                        if (scanlineRole) {
                            tintPtr = &style.scanlineRolePaint;
                            strokePtr = &style.scanlineRolePaint;
                            stroke2Ptr = &style.scanlineRolePaint;
                            decorPtr = &style.scanlineRolePaint;
                        } else if (scanlineFollows || scanlineBrighten) {
                            const bool afterState = !scanlineFollowBefore;
                            tintFill = brightenPaintHsvValue(
                                afterState ? edgeStyle->afterFillPaint
                                           : edgeStyle->beforeFillPaint,
                                scanlineBrightness
                            );
                            strokeFill = brightenPaintHsvValue(
                                afterState ? edgeStyle->afterStrokePaint
                                           : edgeStyle->beforeStrokePaint,
                                scanlineBrightness
                            );
                            stroke2Fill = brightenPaintHsvValue(
                                afterState ? edgeStyle->afterStroke2Paint
                                           : edgeStyle->beforeStroke2Paint,
                                scanlineBrightness
                            );
                            decorFill = brightenPaintHsvValue(
                                afterState ? edgeStyle->afterDecorPaint
                                           : edgeStyle->beforeDecorPaint,
                                scanlineBrightness
                            );
                            tintPtr = &tintFill;
                            strokePtr = &strokeFill;
                            stroke2Ptr = &stroke2Fill;
                            decorPtr = &decorFill;
                        }
                        const auto slotColor = [&](
                            const PaintStyle *fill,
                            const RgbaColor &fallback
                        ) {
                            if (fill == nullptr) {
                                return fallback;
                            }
                            const std::string &mode = fill->mode;
                            if (mode == "gradient_horizontal"
                                || mode == "gradient_vertical"
                                || mode == "split_vertical") {
                                return sampleFillColor(
                                    fill, anchorNormX, anchorNormY, fallback
                                );
                            }
                            return paintSolidColor(*fill);
                        };
                        // 几何来源：跟随/提亮 → 锋面字符样式；role → Python
                        // 物化值；其余 → 行样式。尺寸换算到源图像素：
                        // srcPx = scenePx × naturalH / (fontScene × dpr)，与
                        // CPU「效果宽度 × (图高/字号)」逐项等价。
                        const bool useRoleGeometry = scanlineRole
                            && style.scanlineImageRoleFontSize >= 0.0f;
                        const TextStyle *geometryStyle = &style;
                        float geometryStroke = 0.0f;
                        float geometryStroke2 = 0.0f;
                        float geometryGlowRadius = 0.0f;
                        float geometryShadowX = 0.0f;
                        float geometryShadowY = 0.0f;
                        float geometryFont = 1.0f;
                        std::string geometryDecoration = "none";
                        if (useRoleGeometry) {
                            geometryStroke =
                                style.scanlineImageRoleStrokeWidth;
                            geometryStroke2 =
                                style.scanlineImageRoleStroke2Width;
                            geometryGlowRadius =
                                style.scanlineImageRoleGlowRadius;
                            geometryShadowX =
                                style.scanlineImageRoleShadowOffsetX;
                            geometryShadowY =
                                style.scanlineImageRoleShadowOffsetY;
                            geometryFont = style.scanlineImageRoleFontSize;
                            geometryDecoration =
                                style.scanlineImageRoleDecorationKind;
                        } else {
                            if (scanlineFollows || scanlineBrighten) {
                                geometryStyle = edgeStyle;
                            }
                            geometryStroke = geometryStyle->strokeWidth;
                            geometryStroke2 = geometryStyle->stroke2Width;
                            geometryGlowRadius =
                                geometryStyle->glowConcentrationLevel >= 0
                                ? geometryStyle->glowAfterRadius
                                : 0.0f;
                            geometryShadowX = geometryStyle->shadowOffsetX;
                            geometryShadowY = geometryStyle->shadowOffsetY;
                            geometryFont = geometryStyle->fontSize;
                            geometryDecoration = geometryStyle->decorationKind;
                        }
                        // 效果几何换算（2026-10 用户口径，与 Python
                        // _decor_plan 同口径）：按图片显示后长边与画布的
                        // 无量纲比值 effectRatio = max(自然宽,自然高) ×
                        // 尺寸% / 1080 折算，宽度/发光半径向上取整；不再按
                        // 字号折算。先折算成场景像素再除 drawScale 进源图。
                        const float effectRatio =
                            std::max(naturalW, naturalH)
                            * std::max(style.scanlineImageScale, 0.1f)
                            / 1080.0f;
                        const float srcCap = std::max(naturalH * 0.5f, 4.0f);
                        const auto srcWidth = [&](float scenePx) {
                            const float converted =
                                std::ceil(scenePx * effectRatio);
                            if (converted <= 0.0f) {
                                return 0;
                            }
                            const int srcPx = static_cast<int>(
                                std::lround(converted / drawScale)
                            );
                            return std::clamp(srcPx, 1, static_cast<int>(srcCap));
                        };
                        effects::ScanlineImageDecor decor;
                        decor.tint = style.scanlineImageTint;
                        decor.tintColor = slotColor(tintPtr, baseColor);
                        decor.tintStrength = std::clamp(
                            style.scanlineImageTintStrength, 0, 100
                        );
                        if (style.scanlineImageStroke) {
                            decor.strokeWidth = srcWidth(geometryStroke);
                            decor.strokeColor =
                                slotColor(strokePtr, baseColor);
                            decor.stroke2Width = srcWidth(geometryStroke2);
                            decor.stroke2Color =
                                slotColor(stroke2Ptr, baseColor);
                        }
                        if (style.scanlineImageDecor) {
                            if (geometryDecoration == "glow") {
                                decor.glow = true;
                                decor.glowRadius =
                                    srcWidth(geometryGlowRadius);
                                decor.glowColor =
                                    slotColor(decorPtr, baseColor);
                            } else if (geometryDecoration == "shadow") {
                                decor.shadow = true;
                                // 阴影偏移按同一比值浮点缩放（不取整）。
                                decor.shadowOffsetX =
                                    geometryShadowX * effectRatio / drawScale;
                                decor.shadowOffsetY =
                                    geometryShadowY * effectRatio / drawScale;
                                decor.shadowColor =
                                    slotColor(decorPtr, baseColor);
                            }
                        }
                        const bool hasDecor = decor.tint || decor.shadow
                            || decor.glow || decor.strokeWidth > 0
                            || decor.stroke2Width > 0;
                        D2D1_MATRIX_3X2_F previousImageTransform =
                            D2D1::Matrix3x2F::Identity();
                        context->GetTransform(&previousImageTransform);
                        context->SetTransform(realizationBaseTransform);
                        const float imageOpacity =
                            std::clamp(shapeOpacity, 0.0f, 1.0f);
                        if (hasDecor) {
                            Impl::CachedScanlineImage &mutableCache =
                                impl_->scanlineImage;
                            if (mutableCache.decorFrame != frameIndex
                                || mutableCache.decorAnchorX != quantX
                                || mutableCache.decorAnchorY != quantY
                                || !(mutableCache.decorParams == decor)
                                || !mutableCache.decorBitmap) {
                                mutableCache.decorBitmap.Reset();
                                const effects::ScanlineImageComposite
                                    composite =
                                        effects::scanlineImageCompositePixels(
                                            sourceFrame, sourceStride,
                                            sourceWidth, sourceHeight, decor
                                        );
                                if (!composite.pixels.empty()) {
                                    const D2D1_BITMAP_PROPERTIES1
                                        compositeProperties =
                                            D2D1::BitmapProperties1(
                                                D2D1_BITMAP_OPTIONS_NONE,
                                                D2D1::PixelFormat(
                                                    DXGI_FORMAT_B8G8R8A8_UNORM,
                                                    D2D1_ALPHA_MODE_PREMULTIPLIED
                                                ),
                                                96.0f,
                                                96.0f
                                            );
                                    checkHr(
                                        context->CreateBitmap(
                                            D2D1::SizeU(
                                                static_cast<UINT32>(
                                                    composite.width
                                                ),
                                                static_cast<UINT32>(
                                                    composite.height
                                                )
                                            ),
                                            composite.pixels.data(),
                                            static_cast<UINT32>(
                                                composite.width * 4
                                            ),
                                            &compositeProperties,
                                            mutableCache.decorBitmap
                                                .ReleaseAndGetAddressOf()),
                                        "ID2D1DeviceContext::CreateBitmap"
                                        "(scanline image decor)",
                                        device_
                                    );
                                    mutableCache.decorMargin =
                                        composite.margin;
                                    mutableCache.decorFrame = frameIndex;
                                    mutableCache.decorAnchorX = quantX;
                                    mutableCache.decorAnchorY = quantY;
                                    mutableCache.decorParams = decor;
                                }
                            }
                            if (mutableCache.decorBitmap) {
                                const float marginScene =
                                    static_cast<float>(
                                        mutableCache.decorMargin
                                    ) * drawScale;
                                const D2D1_SIZE_F decorSize =
                                    mutableCache.decorBitmap->GetSize();
                                const float decorLeft =
                                    anchorX - targetW * 0.5f - marginScene;
                                const float decorTop =
                                    anchorY - targetH * 0.5f - marginScene;
                                const D2D1_RECT_F decorDestination =
                                    D2D1::RectF(
                                        decorLeft,
                                        decorTop,
                                        decorLeft
                                            + decorSize.width * drawScale,
                                        decorTop
                                            + decorSize.height * drawScale
                                    );
                                context->DrawBitmap(
                                    mutableCache.decorBitmap.Get(),
                                    &decorDestination,
                                    imageOpacity,
                                    D2D1_BITMAP_INTERPOLATION_MODE_LINEAR
                                );
                            }
                        } else {
                            const D2D1_RECT_F imageDestination =
                                D2D1::RectF(
                                    anchorX - targetW * 0.5f,
                                    anchorY - targetH * 0.5f,
                                    anchorX + targetW * 0.5f,
                                    anchorY + targetH * 0.5f
                                );
                            context->DrawBitmap(
                                bodyBitmap,
                                &imageDestination,
                                imageOpacity,
                                D2D1_BITMAP_INTERPOLATION_MODE_LINEAR
                            );
                        }
                        context->SetTransform(previousImageTransform);
                    }
                }
            } else if (style.scanlineShape == "bubble") {
                // 水泡：从锋面底部连续冒泡；中心一条浅蓝光柱延伸到注音层，
                // 偶数号水泡在光柱后、奇数号在前，形成前后遮挡。
                const float bubbleT = static_cast<float>(tMs) / 1000.0f;
                const float bottom = line->bounds.bottom + lineHeight * 0.01f;
                float rise = lineHeight * 1.55f;
                const float spread = std::max(
                    lineHeight * 0.24f, fontPx * 0.22f
                );
                float pillarHeight = lineHeight * 1.65f;
                const float centerY0 = (
                    line->bounds.top + line->bounds.bottom
                ) * 0.5f;
                float pillarTop = centerY0 - pillarHeight * 0.5f
                    - pillarHeight * 0.12f;
                const float pillarBottom = pillarTop + pillarHeight;
                if (targetTop < pillarTop && targetTop < 1.0e29f) {
                    pillarTop = targetTop;
                    pillarHeight = std::max(
                        pillarBottom - pillarTop, lineHeight * 1.65f
                    );
                }
                rise = std::max(rise, bottom - pillarTop + fontPx * 0.10f);
                const float pillarWidth = std::max(
                    fontPx * 0.42f, lineHeight * 0.22f
                );
                const auto unit = [](std::uint8_t channel) {
                    return static_cast<float>(channel) / 255.0f;
                };
                const D2D1_COLOR_F bubbleBase = D2D1::ColorF(
                    unit(outerColor.red), unit(outerColor.green),
                    unit(outerColor.blue), 1.0f
                );
                const D2D1_COLOR_F bubbleEdge = D2D1::ColorF(
                    unit(innerColor.red), unit(innerColor.green),
                    unit(innerColor.blue), 1.0f
                );
                const D2D1_COLOR_F bubbleHighlight = D2D1::ColorF(
                    unit(coreColor.red), unit(coreColor.green),
                    unit(coreColor.blue), 1.0f
                );
                Microsoft::WRL::ComPtr<ID2D1SolidColorBrush> bubbleFill;
                Microsoft::WRL::ComPtr<ID2D1SolidColorBrush> bubbleRim;
                Microsoft::WRL::ComPtr<ID2D1SolidColorBrush> bubbleHi;
                Microsoft::WRL::ComPtr<ID2D1SolidColorBrush> bubbleCore;
                context->CreateSolidColorBrush(bubbleBase, &bubbleFill);
                context->CreateSolidColorBrush(bubbleEdge, &bubbleRim);
                context->CreateSolidColorBrush(bubbleHighlight, &bubbleHi);
                context->CreateSolidColorBrush(bubbleEdge, &bubbleCore);
                Microsoft::WRL::ComPtr<ID2D1LinearGradientBrush> pillarBrush =
                    createScanlinePillarBrush(
                        context,
                        bubbleBase,
                        D2D1::Point2F(wipeEdge, pillarTop),
                        D2D1::Point2F(wipeEdge, pillarTop + pillarHeight)
                    );
                D2D1_MATRIX_3X2_F previousTransform =
                    D2D1::Matrix3x2F::Identity();
                context->GetTransform(&previousTransform);
                context->SetTransform(realizationBaseTransform);

                const auto drawBubble = [&](int i, bool inFront) {
                    const auto index = static_cast<std::uint32_t>(i);
                    const float phase = fxUnitHash(index, 601u);
                    const float speed = 0.80f
                        + 0.50f * fxUnitHash(index, 602u);
                    const float cycle = std::fmod(
                        phase + bubbleT * speed, 1.0f
                    );
                    const float fade = std::min(cycle / 0.08f, 1.0f)
                        * std::min((1.0f - cycle) / 0.20f, 1.0f);
                    if (fade <= 0.0f) {
                        return;
                    }
                    const float depthAlpha = inFront ? 1.0f : 0.58f;
                    const float depthSize = inFront ? 1.0f : 0.88f;
                    const float x = wipeEdge
                        + (fxUnitHash(index, 603u) - 0.5f) * spread * 2.0f
                        + std::sin(
                            bubbleT * 2.6f + phase * 6.2831853f
                        ) * fontPx * 0.045f;
                    const float y = bottom - cycle * rise;
                    const float size = fontPx * (
                        0.060f + 0.060f * fxUnitHash(index, 604u)
                    ) * (0.65f + 0.45f * cycle) * depthSize;
                    if (size <= 0.5f) {
                        return;
                    }
                    const float lineWidth = std::max(
                        line->bounds.right - line->bounds.left, 1.0f
                    );
                    const float lineHeightValue = std::max(
                        line->bounds.bottom - line->bounds.top, 1.0f
                    );
                    const RgbaColor bubbleSample = sampleFillColor(
                        shapeFill,
                        (x - line->bounds.left) / lineWidth,
                        (y - line->bounds.top) / lineHeightValue,
                        outerColor
                    );
                    const RgbaColor bubbleSampleRim = lighten(bubbleSample, 0.30f);
                    const RgbaColor bubbleSampleHi = lighten(bubbleSample, 0.60f);
                    const float alpha = std::clamp(
                        shapeOpacity * fade * depthAlpha, 0.0f, 1.0f
                    );
                    bubbleFill->SetColor(D2D1::ColorF(
                        unit(bubbleSample.red), unit(bubbleSample.green),
                        unit(bubbleSample.blue), alpha * 0.27f
                    ));
                    bubbleRim->SetColor(D2D1::ColorF(
                        unit(bubbleSampleRim.red), unit(bubbleSampleRim.green),
                        unit(bubbleSampleRim.blue), alpha
                    ));
                    context->FillEllipse(
                        D2D1::Ellipse(D2D1::Point2F(x, y), size, size),
                        bubbleFill.Get()
                    );
                    context->DrawEllipse(
                        D2D1::Ellipse(D2D1::Point2F(x, y), size, size),
                        bubbleRim.Get(), std::max(0.8f, size * 0.10f)
                    );
                    bubbleHi->SetColor(D2D1::ColorF(
                        unit(bubbleSampleHi.red), unit(bubbleSampleHi.green),
                        unit(bubbleSampleHi.blue), alpha
                    ));
                    context->FillEllipse(
                        D2D1::Ellipse(
                            D2D1::Point2F(
                                x - size * 0.32f, y - size * 0.32f
                            ),
                            size * 0.18f, size * 0.18f
                        ),
                        bubbleHi.Get()
                    );
                };

                const auto drawPillar = [&]() {
                    if (pillarBrush == nullptr) {
                        return;
                    }
                    const float layerOpacities[3] = {0.35f, 0.55f, 0.45f};
                    const float layerScales[3] = {1.0f, 0.58f, 0.24f};
                    const float pillarPulse = 0.90f
                        + 0.10f * std::sin(bubbleT * 3.2f);
                    for (int layer = 0; layer < 3; ++layer) {
                        const float width = std::max(
                            pillarWidth * layerScales[layer] * pillarPulse,
                            2.0f
                        );
                        pillarBrush->SetOpacity(std::clamp(
                            shapeOpacity * layerOpacities[layer],
                            0.0f, 1.0f
                        ));
                        const D2D1_RECT_F rect = D2D1::RectF(
                            wipeEdge - width * 0.5f,
                            pillarTop,
                            wipeEdge + width * 0.5f,
                            pillarTop + pillarHeight
                        );
                        context->FillRoundedRectangle(
                            D2D1::RoundedRect(
                                rect, width * 0.5f, width * 0.5f
                            ),
                            pillarBrush.Get()
                        );
                    }
                };

                for (int i = 0; i < 18; i += 2) {
                    drawBubble(i, false);
                }
                drawPillar();
                // 中心高亮棒由普通扫字线带按字形绘制；这里只保留外围水泡/光柱。
                for (int i = 1; i < 18; i += 2) {
                    drawBubble(i, true);
                }
                context->SetTransform(previousTransform);
            } else {
                // 烈焰棒：细长发光棒 + 两侧火舌；棒心在扫字线锋面。
                const float baseWidth = std::max(
                    style.scanlineWidth * 4.0f, lineHeight * 0.70f
                );
                const float baseHeight = std::max(
                    lineHeight * 1.65f, baseWidth * 2.7f
                );
                // 呼吸只改缎带绕柱半径；柱体向上覆盖注音最外沿。
                const float columnWidth = baseWidth;
                float columnHeight = baseHeight;
                const float centerY = (
                    line->bounds.top + line->bounds.bottom
                ) * 0.5f;
                float top = centerY - columnHeight * 0.5f
                    - columnHeight * 0.12f;
                const float bottom = top + columnHeight;
                if (targetTop < top && targetTop < 1.0e29f) {
                    top = targetTop;
                    columnHeight = std::max(bottom - top, baseHeight);
                }
                const float left = wipeEdge - columnWidth * 0.5f;
                constexpr std::uint32_t kColumnRasterWidth = 72;
                constexpr std::uint32_t kColumnRasterHeight = 108;
                const std::vector<std::uint8_t> columnPixels =
                    scanlineColumnPixels(
                        style.scanlineShape, outerColor, innerColor, coreColor,
                        shapeFill, tMs, kColumnRasterWidth, kColumnRasterHeight,
                        (left - line->bounds.left) / std::max(
                            line->bounds.right - line->bounds.left, 1.0f
                        ),
                        columnWidth / std::max(
                            line->bounds.right - line->bounds.left, 1.0f
                        )
                    );
                if (!columnPixels.empty()) {
                    auto columnBitmap = createScanlineColumnBitmap(
                        context, columnPixels.data(), kColumnRasterWidth,
                        kColumnRasterHeight, device_
                    );
                    if (columnBitmap) {
                        D2D1_MATRIX_3X2_F previousTransform =
                            D2D1::Matrix3x2F::Identity();
                        context->GetTransform(&previousTransform);
                        context->SetTransform(realizationBaseTransform);
                        const D2D1_RECT_F destination = D2D1::RectF(
                            left, top, left + columnWidth, top + columnHeight
                        );
                        context->DrawBitmap(
                            columnBitmap.Get(),
                            &destination,
                            std::clamp(shapeOpacity, 0.0f, 1.0f),
                            D2D1_BITMAP_INTERPOLATION_MODE_LINEAR
                        );
                        context->SetTransform(previousTransform);
                    }
                }
            }
        }
        };
        const auto drawRubyGlyphLayers = [&](std::size_t rubyIndex,
                                               std::size_t index,
                                               ID2D1Brush *fill,
                                               ID2D1Brush *stroke,
                                               ID2D1Brush *stroke2) {
            constexpr bool protect = true;
            const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
            const TextStyle &rubyStyle = rubyStyleFor(ruby.styleIndex);
            ID2D1Geometry *geometry = rubyGeometryAt(rubyIndex, index);
            ID2D1Geometry *animatedStroke2 = rubyStroke2GeometryAt(
                rubyIndex, index
            );
            const Impl::CachedChar *rubyChar = index < ruby.chars.size()
                ? &ruby.chars[index]
                : nullptr;
            const D2D1_MATRIX_3X2_F identityTransform =
                D2D1::Matrix3x2F::Identity();
            const bool rubyTransformed = rubyUnitTransformed(ruby, index);
            // 与主字形同口径：存在即用（2026-10 用户二次确认）。
            const bool realizationEligible = !rubyTransformed;
            if (stroke2 != nullptr && rubyStyle.rubyStroke2Width > 0.0f) {
                if (rubyChar && rubyChar->stroke2Outline && animatedStroke2) {
                    fillStrokeWithRealization(rubyChar->stroke2Realization.Get(),
                        animatedStroke2, stroke2, true,
                        rubyChar->stroke2RealizationTransform, realizationEligible);
                } else if (rubyTransformed && animatedStroke2 != nullptr) {
                    fillCountedStroke(
                        animatedStroke2, stroke2, true
                    );
                } else if (rubyTransformed
                           && impl_->dynamicDirectStrokeEnabled) {
                    drawCountedStroke(
                        geometry, stroke2,
                        std::max(0.0f, rubyStyle.rubyStrokeWidth)
                            + rubyStyle.rubyStroke2Width,
                        true
                    );
                } else {
                    strokeWithRealization(
                        rubyChar != nullptr
                            ? rubyChar->stroke2Realization.Get()
                            : nullptr,
                        geometry, stroke2,
                        std::max(0.0f, rubyStyle.rubyStrokeWidth)
                            + rubyStyle.rubyStroke2Width,
                        true,
                        rubyChar != nullptr
                            ? rubyChar->stroke2RealizationTransform
                            : identityTransform,
                        realizationEligible
                    );
                }
            }
            if (stroke != nullptr && rubyStyle.rubyStrokeWidth > 0.0f) {
                ID2D1Geometry *protectedGeometry = rubyProtectedGeometryAt(
                    rubyIndex, index
                );
                ID2D1Geometry *animatedStroke = rubyStrokeGeometryAt(
                    rubyIndex, index
                );
                if (rubyTransformed && !protect
                    && animatedStroke != nullptr) {
                    fillCountedStroke(
                        animatedStroke, stroke, false
                    );
                } else if (rubyTransformed && !protect
                    && impl_->dynamicDirectStrokeEnabled) {
                    drawCountedStroke(
                        geometry, stroke,
                        rubyStyle.rubyStrokeWidth, false
                    );
                } else if (protect && protectedGeometry != nullptr) {
                    if (rubyTransformed) {
                        fillCountedStroke(
                            protectedGeometry, stroke, false
                        );
                    } else {
                        fillStrokeWithRealization(
                            rubyChar != nullptr
                                ? rubyChar->protectedStrokeRealization.Get()
                                : nullptr,
                            protectedGeometry, stroke, false,
                            rubyChar != nullptr
                                ? rubyChar->protectedStrokeRealizationTransform
                                : identityTransform,
                            realizationEligible
                        );
                    }
                } else {
                    strokeWithRealization(
                        rubyChar != nullptr
                            ? rubyChar->strokeRealization.Get()
                            : nullptr,
                        geometry, stroke, rubyStyle.rubyStrokeWidth,
                        false,
                        rubyChar != nullptr
                            ? rubyChar->strokeRealizationTransform
                            : identityTransform,
                        realizationEligible
                    );
                }
            }
            if (fill != nullptr) {
                fillWithRealization(
                    rubyChar != nullptr ? rubyChar->fillRealization.Get() : nullptr,
                    geometry, fill,
                    rubyChar != nullptr
                        ? rubyChar->fillRealizationTransform
                        : identityTransform,
                    realizationEligible
                );
            }
        };
        auto drawRubyStack = [&](std::size_t rubyIndex, const Impl::CachedRuby &ruby, bool after) {
            const TextStyle &rubyStyle = rubyStyleFor(ruby.styleIndex);
            Microsoft::WRL::ComPtr<ID2D1Brush> fill = paintBrush(
                after ? rubyStyle.rubyAfterFillPaint : rubyStyle.rubyBeforeFillPaint,
                rubyPaintBounds(
                    after ? rubyStyle.rubyAfterFillPaint : rubyStyle.rubyBeforeFillPaint,
                    ruby.fillBounds,
                    ruby.horizontalFillBounds
                ),
                after ? rubyStyle.rubyAfterFill : rubyStyle.rubyBeforeFill
            );
            Microsoft::WRL::ComPtr<ID2D1Brush> stroke = paintBrush(
                after ? rubyStyle.rubyAfterStrokePaint : rubyStyle.rubyBeforeStrokePaint,
                rubyPaintBounds(
                    after ? rubyStyle.rubyAfterStrokePaint : rubyStyle.rubyBeforeStrokePaint,
                    ruby.fillBounds,
                    ruby.horizontalFillBounds
                ),
                after ? rubyStyle.rubyAfterStroke : rubyStyle.rubyBeforeStroke
            );
            Microsoft::WRL::ComPtr<ID2D1Brush> stroke2 = paintBrush(
                after
                    ? rubyStyle.rubyAfterStroke2Paint
                    : rubyStyle.rubyBeforeStroke2Paint,
                rubyPaintBounds(
                    after
                        ? rubyStyle.rubyAfterStroke2Paint
                        : rubyStyle.rubyBeforeStroke2Paint,
                    ruby.fillBounds,
                    ruby.horizontalFillBounds
                ),
                after ? rubyStyle.rubyAfterStroke2 : rubyStyle.rubyBeforeStroke2
            );
            for (std::size_t index = 0; index < ruby.geometries.size(); ++index) {
                ID2D1Geometry *geometry = rubyGeometryAt(rubyIndex, index);
                if (geometry == nullptr) {
                    continue;
                }
                const float rubyOpacity = globalOpacity
                    * rubyUnitOpacityAt(ruby, index);
                fill->SetOpacity(rubyOpacity);
                stroke->SetOpacity(rubyOpacity);
                stroke2->SetOpacity(rubyOpacity);
                bool pushedUtopiaClip = false;
                if (useUtopiaTransition) {
                    // Gate by unit wipe phase like the glow worker and the
                    // main-text body path. A not-yet-started unit must not
                    // paint its after side at all: its ratio-0 edge rests at
                    // the wipe-left (ink minus ruby primary edge / 2), which
                    // sits inside the unit's own stroke2 ring, so clipping
                    // there leaks a sliver of after colour on large stroked
                    // ruby the moment an earlier unit starts wiping. The
                    // before side mirrors it: a finished unit must not paint
                    // its before side (the after stack owns the sung side —
                    // translucent fills would otherwise composite α²), and a
                    // wiping unit keeps only its unsung half.
                    const N3WipePhase phase = rubyUnitWipePhaseAt(
                        ruby, index
                    );
                    if (after) {
                        if (phase == N3WipePhase::Before) {
                            continue;
                        }
                        if (phase == N3WipePhase::Wiping) {
                            const auto [animatedBounds, animatedEdge] =
                                utopiaRubyUnitWipe(
                                    ruby, rubyIndex, index, rubyStyle
                                );
                            const float pad = std::max(
                                rubyStyle.rubyStrokeWidth
                                    + rubyStyle.rubyStroke2Width,
                                2.0f
                            ) + 4.0f;
                            pushAxisAlignedClip(
                                directionalWipeClip(
                                    animatedBounds, animatedEdge, pad, true
                                ),
                                D2D1_ANTIALIAS_MODE_ALIASED
                            );
                            pushedUtopiaClip = true;
                        }
                    } else {
                        if (phase == N3WipePhase::After) {
                            continue;
                        }
                        if (phase == N3WipePhase::Wiping) {
                            const auto [animatedBounds, animatedEdge] =
                                utopiaRubyUnitWipe(
                                    ruby, rubyIndex, index, rubyStyle
                                );
                            const float pad = std::max(
                                rubyStyle.rubyStrokeWidth
                                    + rubyStyle.rubyStroke2Width,
                                2.0f
                            ) + 4.0f;
                            pushAxisAlignedClip(
                                directionalWipeClip(
                                    animatedBounds, animatedEdge, pad, false
                                ),
                                D2D1_ANTIALIAS_MODE_ALIASED
                            );
                            pushedUtopiaClip = true;
                        }
                    }
                }
                drawRubyGlyphLayers(
                    rubyIndex, index, fill.Get(), stroke.Get(), stroke2.Get());
                if (pushedUtopiaClip) {
                    context->PopAxisAlignedClip();
                }
            }
        };
        // 唱字描边闪光：主文字之上、注音之下（painter 同序）。
        if (line->strokeFlashEnabled) {
            context->SetTransform(realizationBaseTransform);
            sharedInstanceTransformActive = false;
            if (!style.vertical) {
                for (std::size_t i = 0; i < line->chars.size(); ++i) {
                    const auto &ch = line->chars[i];
                    const auto &look = ch.styleIndex >= 0 && ch.styleIndex < static_cast<int>(scene.charStyles.size())
                        ? scene.charStyles[ch.styleIndex] : style;
                    drawFlashGlyph(charGeometryAt(i), ch.startMs, look.fontSize, look.strokeWidth, globalOpacity);
                }
            }
        }
        for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
            const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
            const TextStyle &rubyStyle = rubyStyleFor(ruby.styleIndex);
            const float rubyWipeEdge = rubyWipeEdgeAt(ruby);
            const bool rubyComplete = rubyWipeComplete(ruby);
            const float rubyPad = std::max(
                rubyStyle.rubyStrokeWidth + rubyStyle.rubyStroke2Width, 2.0f
            ) + 4.0f;
            const D2D1_RECT_F rubyAfterClip = style.vertical
                ? (reverseVertical
                    ? D2D1::RectF(
                        ruby.bounds.left - rubyPad,
                        rubyWipeEdge,
                        ruby.bounds.right + rubyPad,
                        ruby.bounds.bottom + rubyPad
                    )
                    : D2D1::RectF(
                        ruby.bounds.left - rubyPad,
                        ruby.bounds.top - rubyPad,
                        ruby.bounds.right + rubyPad,
                        rubyWipeEdge
                    ))
                : (rtl
                    ? D2D1::RectF(
                        rubyWipeEdge,
                        fullWipeClipTop,
                        ruby.bounds.right + rubyPad,
                        fullWipeClipBottom
                    )
                    : D2D1::RectF(
                        ruby.bounds.left - rubyPad,
                        fullWipeClipTop,
                        rubyWipeEdge,
                        fullWipeClipBottom
                    ));
            // before 栈按相位走（主文字 pushMainWipeClip 双侧互斥裁剪的
            // 同口径）：未开哨（Before）不裁剪；进行中（Wiping）只画未唱
            // 侧、锋面处与 after 栈按像素分区；唱完（After）不画。此前
            // before 全量垫底 + after 裁剪叠加，半透明注音在已唱区呈 α²
            // 双层——2026-10 用户实测注音文字/描边/描边2 透明度不生效的
            // 根因；不透明配色下 after 完全覆盖 before，观感不变。utopia
            // 的逐单元相位门控在 drawRubyStack 内按 after 形参处理。
            if (!useUtopiaTransition) {
                const N3WipePhase rubyPhase = rubyWipePhaseAt(ruby);
                if (rubyPhase == N3WipePhase::Before) {
                    drawRubyStack(rubyIndex, ruby, false);
                } else if (rubyPhase == N3WipePhase::Wiping) {
                    const D2D1_RECT_F rubyBeforeClip = style.vertical
                        ? (reverseVertical
                            ? D2D1::RectF(
                                ruby.bounds.left - rubyPad,
                                ruby.bounds.top - rubyPad,
                                ruby.bounds.right + rubyPad,
                                rubyWipeEdge
                            )
                            : D2D1::RectF(
                                ruby.bounds.left - rubyPad,
                                rubyWipeEdge,
                                ruby.bounds.right + rubyPad,
                                ruby.bounds.bottom + rubyPad
                            ))
                        : (rtl
                            ? D2D1::RectF(
                                ruby.bounds.left - rubyPad,
                                fullWipeClipTop,
                                rubyWipeEdge,
                                fullWipeClipBottom
                            )
                            : D2D1::RectF(
                                rubyWipeEdge,
                                fullWipeClipTop,
                                ruby.bounds.right + rubyPad,
                                fullWipeClipBottom
                            ));
                    pushAxisAlignedClip(
                        rubyBeforeClip, D2D1_ANTIALIAS_MODE_ALIASED
                    );
                    drawRubyStack(rubyIndex, ruby, false);
                    context->PopAxisAlignedClip();
                }
            } else {
                drawRubyStack(rubyIndex, ruby, false);
            }
            if (rubyPhaseVisible(ruby, rubyWipeEdge, true)) {
                if (!useUtopiaTransition && !rubyComplete) {
                    pushAxisAlignedClip(
                        rubyAfterClip, D2D1_ANTIALIAS_MODE_ALIASED
                    );
                }
                drawRubyStack(rubyIndex, ruby, true);
                if (!useUtopiaTransition && !rubyComplete) {
                    context->PopAxisAlignedClip();
                }
            }
        }

        // 注音按自己的分音时间闪光，沿当前帧的字形绘制，避开走字裁剪。
        if (line->strokeFlashEnabled && !style.vertical) {
            context->SetTransform(realizationBaseTransform);
            sharedInstanceTransformActive = false;
            for (std::size_t r = 0; r < line->rubies.size(); ++r) {
                const auto &ruby = line->rubies[r];
                const auto &look = rubyStyleFor(ruby.styleIndex);
                for (std::size_t u = 0; u < std::min(ruby.chars.size(), ruby.geometries.size()); ++u)
                    drawFlashGlyph(rubyGeometryAt(r, u), ruby.chars[u].startMs, look.rubyFontSize,
                                   look.rubyStrokeWidth, globalOpacity * rubyUnitOpacityAt(ruby, u));
            }
        }

        // 前层装饰粒子：画在注音之后（2026-10-18 用户口径：本体在主
        // 文字前、生长时不应被注音压住；front 统一盖过正文与注音）。
        if (!line->bursts.empty()) {
            context->SetTransform(realizationBaseTransform);
            sharedInstanceTransformActive = false;
            drawFxBursts(true);
        }

        // Ruby uses the same inner-only feathering as the main text.
        if (scanlineActive && !scanlineStripSuppressed && scanlineAlpha > 0.0f
            ) {
            if (scanlineRubyGlow.blur != nullptr) {
                drawScanlineGlowLayer(scanlineRubyGlow);
            }
            context->SetTransform(realizationBaseTransform);
            sharedInstanceTransformActive = false;
            for (std::size_t rubyIndex = 0; rubyIndex < line->rubies.size(); ++rubyIndex) {
                const Impl::CachedRuby &ruby = line->rubies[rubyIndex];
                const TextStyle &rubyStyle = rubyStyleFor(ruby.styleIndex);
                const float rubySolidPad = std::max(
                    rubyStyle.rubyStrokeWidth + rubyStyle.rubyStroke2Width, 2.0f
                ) + 4.0f;
                for (std::size_t unitIndex = 0;
                     unitIndex < ruby.geometries.size(); ++unitIndex) {
                    ID2D1Geometry *geometry = rubyGeometryAt(rubyIndex, unitIndex);
                    if (geometry == nullptr) {
                        continue;
                    }
                    D2D1_RECT_F band{};
                    if (useUtopiaTransition) {
                        if (rubyUnitWipePhaseAt(ruby, unitIndex)
                            != N3WipePhase::Wiping) {
                            continue;
                        }
                        const auto animated = utopiaRubyUnitWipe(
                            ruby, rubyIndex, unitIndex, rubyStyle
                        );
                        band = scanlineBandRect(animated.first, animated.second);
                    } else {
                        // Per-unit gate (closed window, like the main text):
                        // a group-level band keeps the highlight parked on
                        // the resting group front through intra-group gaps
                        // and paints not-yet-started units near it. The
                        // active unit's own front is the group front, so
                        // gating to in-window units loses nothing.
                        const Impl::CachedChar *unit =
                            unitIndex < ruby.chars.size()
                                ? &ruby.chars[unitIndex]
                                : nullptr;
                        const int unitStart = unit ? wipeStartMs(*unit) : 0;
                        const int unitEnd = unit ? wipeEndMs(*unit) : -1;
                        if (!(unitStart != unitEnd
                                && unitStart <= tMs && tMs <= unitEnd)) {
                            continue;
                        }
                        band = scanlineBandRect(ruby.bounds, rubyWipeEdgeAt(ruby));
                    }
                    if (!rectsOverlap(
                            band,
                            expandedRect(ruby.bounds, rubySolidPad)
                        )) {
                        continue;
                    }
                    const float edge = style.vertical
                        ? (band.top + band.bottom) * 0.5f
                        : (band.left + band.right) * 0.5f;
                    const auto featherSlices = scanlineFeatherSlices(edge);
                    for (bool after : {false, true}) {
                        // 跟随字体：整条带固定用一态（与主文字循环同口径）。
                        const bool sourceAfter = scanlineFollows
                            ? scanlineFollowAfter
                            : after;
                        for (int layer = 0; layer < 3; ++layer) {
                            const PaintStyle &sourcePaint = layer == 0
                                ? (sourceAfter ? rubyStyle.rubyAfterStroke2Paint
                                         : rubyStyle.rubyBeforeStroke2Paint)
                                : (layer == 1
                                    ? (sourceAfter ? rubyStyle.rubyAfterStrokePaint
                                             : rubyStyle.rubyBeforeStrokePaint)
                                    : (sourceAfter ? rubyStyle.rubyAfterFillPaint
                                             : rubyStyle.rubyBeforeFillPaint));
                            const RgbaColor &sourceColor = layer == 0
                                ? (sourceAfter ? rubyStyle.rubyAfterStroke2
                                         : rubyStyle.rubyBeforeStroke2)
                                : (layer == 1
                                    ? (sourceAfter ? rubyStyle.rubyAfterStroke
                                             : rubyStyle.rubyBeforeStroke)
                                    : (sourceAfter ? rubyStyle.rubyAfterFill
                                             : rubyStyle.rubyBeforeFill));
                            if ((layer == 0 && rubyStyle.rubyStroke2Width <= 0.0f)
                                || (layer == 1 && rubyStyle.rubyStrokeWidth <= 0.0f)) {
                                continue;
                            }
                            const PaintStyle paint = scanlinePaintFor(sourcePaint);
                            const RgbaColor color = scanlineColorFor(sourceColor);
                            Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrush(
                                paint, rubyPaintBounds(
                                    paint, ruby.fillBounds,
                                    ruby.horizontalFillBounds
                                ), color
                            );
                            for (const auto &[sliceRect, sliceAlpha] : featherSlices) {
                                brush->SetOpacity(
                                    globalOpacity * rubyUnitOpacityAt(ruby, unitIndex)
                                        * scanlineAlpha * sliceAlpha
                                );
                                pushAxisAlignedClip(
                                    sliceRect, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE
                                );
                                // Same physical-pixel partition as the main
                                // scanline slices: identical before/after
                                // highlight colours must not lose the front
                                // column to two complementary AA clips.
                                pushScanlineStateClipMode(
                                    edge, after,
                                    D2D1_ANTIALIAS_MODE_ALIASED
                                );
                                drawRubyGlyphLayers(
                                    rubyIndex, unitIndex,
                                    layer == 2 ? brush.Get() : nullptr,
                                    layer == 1 ? brush.Get() : nullptr,
                                    layer == 0 ? brush.Get() : nullptr);
                                context->PopAxisAlignedClip();
                                context->PopAxisAlignedClip();
                            }
                        }
                    }
                }
            }
        }
        // 文字与注音全部画完后再补画烈焰棒/水泡，确保盖在 ruby 之上。
        drawScanlineShapes();
        restoreRealizationBaseTransform();
        if (signalState.visible
            && (style.volumeEnabled ? style.volumeOpacity : style.litOpacity) > 0.0f
            && signalState.opacity > 0.0f) {
            // 图层在块首推入、块尾弹出：块内所有笔刷（发光合成 + 柱体各
            // 层）都以 flashBrushAlpha 参与绘制，闪烁分量由图层统一承载。
            if (volumeFlashLayerActive) {
                volumeFlashLayer.push();
            }
            context->SetTransform(withViewport(D2D1::Matrix3x2F::Translation(signalDx, dy)));
            const float signalGroupOpacity = std::clamp(
                (style.volumeEnabled ? style.volumeOpacity : style.litOpacity)
                    * flashBrushAlpha
                    // 行级 OpacityLayer 正常时该值为 1（透明度由图层
                    // 统一承载）；图层不可用的逐笔刷兜底路径里它是
                    // 入退场动画透明度，信号必须与正文同乘。
                    * lineAnimationOpacity,
                0.0f,
                1.0f
            );
            auto signalBrush = [&](const RgbaColor &color) {
                PaintStyle paint;
                paint.mode = "solid";
                paint.color = color;
                return paintBrush(paint, line->fillBounds, color);
            };
            auto normalFill = signalBrush(style.volumeFill);
            auto normalStroke = signalBrush(style.volumeStroke);
            auto overlayFill = signalBrush(style.volumeOverlayFill);
            auto overlayStroke = signalBrush(style.volumeOverlayStroke);
            const float groupX = style.volumeOffsetX - signalGeometry.groupWidth;

            // 的柱按同一曲线在其覆盖窗口内放大-缩回（fill 阶段折算与
            // Painter 相同：先扣闪烁段再按柱均分）。
            const bool barZoomPulse = volumeAutoDecorated
                && line->karaokeAnimation == "utopia"
                && line->zoomPulseEnabled;
            float barFillDuration = static_cast<float>(signalActiveDuration);
            float barFlashDuration = 0.0f;
            if (style.volumeFlashTimes > 0
                && style.volumeFlashDurationRatio > 0.0f) {
                barFillDuration = signalActiveDuration
                    / (style.volumeFlashTimes * style.volumeFlashDurationRatio
                        + 1.0f);
                barFlashDuration = std::max(
                    static_cast<float>(signalActiveDuration) - barFillDuration,
                    0.0f
                );
            }
            const int barElapsed = std::clamp(
                tMs - (signalEndMs - signalActiveDuration),
                0,
                std::max(signalActiveDuration - 1, 0)
            );
            const float barFillElapsed = std::max(
                static_cast<float>(barElapsed) - barFlashDuration, 0.0f
            );
            // auto 档发光合成：源已预烘焙，这里套柱动画矩阵（含整字放大）
            // 后逐层 DrawImage（blur-then-transform）。
            for (VolumeBarGlowLayer &layer : volumeBarGlowLayers) {
                const D2D1_RECT_F barRect = volumeBarRectAt(layer.barIndex);
                BarAnimationState barAnimation = barAnimationAt(
                    layer.barIndex,
                    (barRect.left + barRect.right) * 0.5f,
                    (barRect.top + barRect.bottom) * 0.5f
                );
                if (barAnimation.opacity <= 0.0f) {
                    continue;
                }
                float pulse = 1.0f;
                if (barZoomPulse && barFillDuration > 0.0f) {
                    const int barStart = static_cast<int>(
                        barFillDuration * layer.barIndex / signalGeometry.count
                    );
                    const int barEnd = static_cast<int>(
                        barFillDuration * (layer.barIndex + 1)
                            / signalGeometry.count
                    );
                    pulse = zoomPulseScale(
                        static_cast<int>(barFillElapsed),
                        barStart,
                        barEnd,
                        style.zoomPulseCurveLevel,
                        style.zoomPulsePeakPct
                    );
                }
                if (pulse != 1.0f) {
                    barAnimation.matrix = barCenteredMatrix(
                        0.0f, 0.0f, 0.0f, pulse, pulse, 0.0f,
                        (barRect.left + barRect.right) * 0.5f,
                        (barRect.top + barRect.bottom) * 0.5f
                    ) * barAnimation.matrix;
                }
                const D2D1_MATRIX_3X2_F base =
                    D2D1::Matrix3x2F::Translation(signalDx, dy);
                context->SetTransform(
                    withViewport(barAnimation.matrix * base)
                );
                for (int sigma : layer.sigmas) {
                    checkHr(
                        layer.blur->SetValue(
                            D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION,
                            static_cast<float>(sigma)
                        ),
                        "ID2D1Effect::SetValue(volume bar glow sigma)",
                        device_
                    );
                    context->DrawImage(
                        layer.blur,
                        D2D1::Point2F(
                            layer.layerRect.left, layer.layerRect.top
                        ),
                        D2D1::RectF(
                            0.0f,
                            0.0f,
                            layer.layerRect.right - layer.layerRect.left,
                            layer.layerRect.bottom - layer.layerRect.top
                        )
                    );
                }
                context->SetTransform(
                    withViewport(D2D1::Matrix3x2F::Translation(signalDx, dy))
                );
            }
            auto drawColumn = [&](int index, bool overlay) {
                const D2D1_RECT_F rectF = volumeBarRectAt(index);
                const D2D1_ROUNDED_RECT rect = volumeBarRoundedRectAt(index);
                const float centerX = (rectF.left + rectF.right) * 0.5f;
                const float centerY = (rectF.top + rectF.bottom) * 0.5f;
                BarAnimationState barAnimation = barAnimationAt(
                    index, centerX, centerY
                );
                if (barAnimation.opacity <= 0.0f) {
                    return;
                }
                float pulse = 1.0f;
                if (barZoomPulse && barFillDuration > 0.0f) {
                    const int barStart = static_cast<int>(
                        barFillDuration * index / signalGeometry.count
                    );
                    const int barEnd = static_cast<int>(
                        barFillDuration * (index + 1) / signalGeometry.count
                    );
                    pulse = zoomPulseScale(
                        static_cast<int>(barFillElapsed),
                        barStart,
                        barEnd,
                        style.zoomPulseCurveLevel,
                        style.zoomPulsePeakPct
                    );
                }
                if (pulse != 1.0f) {
                    barAnimation.matrix
                        = barCenteredMatrix(
                            0.0f, 0.0f, 0.0f, pulse, pulse, 0.0f,
                            centerX, centerY
                        )
                        * barAnimation.matrix;
                }
                // 填充/描边/阴影都在同一柱动画变换内绘制（utopia 翻转/飞行
                // 时跟着柱体走）；绘制完恢复组级基准变换。
                const D2D1_MATRIX_3X2_F base =
                    D2D1::Matrix3x2F::Translation(signalDx, dy);
                const bool transformed = !barAnimation.matrix.IsIdentity();
                if (transformed) {
                    // 柱矩阵定义在柱局部坐标（rect 坐标），必须先于组平移
                    // 生效：v·barM·base·viewport（行向量，左到右依次应用）。
                    context->SetTransform(
                        withViewport(barAnimation.matrix * base)
                    );
                }
                const float barOpacity = signalGroupOpacity
                    * barAnimation.opacity;
                if (volumeAutoDecorated) {
                    const PaintStyle &fillPaint = overlay
                        ? barDecor.afterFillPaint
                        : barDecor.beforeFillPaint;
                    const PaintStyle &strokePaint = overlay
                        ? barDecor.afterStrokePaint
                        : barDecor.beforeStrokePaint;
                    const PaintStyle &stroke2Paint = overlay
                        ? barDecor.afterStroke2Paint
                        : barDecor.beforeStroke2Paint;
                    const PaintStyle &decorPaint = overlay
                        ? barDecor.afterDecorPaint
                        : barDecor.beforeDecorPaint;
                    const RgbaColor &fillColor = overlay
                        ? barDecor.afterFill
                        : barDecor.beforeFill;
                    const RgbaColor &strokeColor = overlay
                        ? barDecor.afterStroke
                        : barDecor.beforeStroke;
                    const RgbaColor &stroke2Color = overlay
                        ? barDecor.afterStroke2
                        : barDecor.beforeStroke2;
                    const RgbaColor &decorColor = overlay
                        ? barDecor.afterDecor
                        : barDecor.beforeDecor;
                    // 渐变/图片填充的画刷跨度 = 柱组外接框（与 Painter 的
                    // group_rect 同口径）。
                    D2D1_RECT_F groupRect = volumeBarRectAt(0);
                    for (int other = 1; other < signalGeometry.count; ++other) {
                        const D2D1_RECT_F otherRect = volumeBarRectAt(other);
                        groupRect = D2D1::RectF(
                            std::min(groupRect.left, otherRect.left),
                            std::min(groupRect.top, otherRect.top),
                            std::max(groupRect.right, otherRect.right),
                            std::max(groupRect.bottom, otherRect.bottom)
                        );
                    }
                    // 阴影装饰：偏移整影（外圈描边宽 + 填充），镜像
                    // drawShadowSilhouette。
                    if (barDecor.decorationKindForState(overlay) == "shadow"
                        && (barDecor.shadowOffsetXForState(overlay) != 0.0f
                            || barDecor.shadowOffsetYForState(overlay) != 0.0f)) {
                        const float shadowDx
                            = barDecor.shadowOffsetXForState(overlay)
                                * volumeDecorScale;
                        const float shadowDy
                            = barDecor.shadowOffsetYForState(overlay)
                                * volumeDecorScale;
                        if (shadowDx != 0.0f || shadowDy != 0.0f) {
                            const float shadowOuter
                                = volumeDecorStroke2Width > 0.0f
                                ? volumeDecorStrokeWidth
                                    + volumeDecorStroke2Width
                                : volumeDecorStrokeWidth;
                            Microsoft::WRL::ComPtr<ID2D1Brush> decorBrush
                                = paintBrush(
                                    decorPaint,
                                    barBrushRect(decorPaint, groupRect),
                                    decorColor
                                );
                            decorBrush->SetOpacity(barOpacity);
                            const D2D1_RECT_F shadowRect = D2D1::RectF(
                                rectF.left + shadowDx,
                                rectF.top + shadowDy,
                                rectF.right + shadowDx,
                                rectF.bottom + shadowDy
                            );
                            const float shadowRadius = std::max(
                                std::min(
                                    shadowRect.right - shadowRect.left,
                                    shadowRect.bottom - shadowRect.top
                                ) * 0.22f,
                                1.0f
                            );
                            const D2D1_ROUNDED_RECT shadowRounded
                                = D2D1::RoundedRect(
                                    shadowRect, shadowRadius, shadowRadius
                                );
                            if (shadowOuter > 0.0f) {
                                context->DrawRoundedRectangle(
                                    shadowRounded,
                                    decorBrush.Get(),
                                    shadowOuter
                                );
                            }
                            context->FillRoundedRectangle(
                                shadowRounded, decorBrush.Get()
                            );
                        }
                    }
                    if (volumeDecorStroke2Width > 0.0f
                        && stroke2Color.alpha > 0) {
                        Microsoft::WRL::ComPtr<ID2D1Brush> stroke2Brush
                            = paintBrush(
                                stroke2Paint,
                                barBrushRect(stroke2Paint, groupRect),
                                stroke2Color
                            );
                        stroke2Brush->SetOpacity(barOpacity);
                        context->DrawRoundedRectangle(
                            rect,
                            stroke2Brush.Get(),
                            volumeDecorStrokeWidth + volumeDecorStroke2Width
                        );
                    }
                    if (volumeDecorStrokeWidth > 0.0f && strokeColor.alpha > 0) {
                        Microsoft::WRL::ComPtr<ID2D1Brush> strokeBrush
                            = paintBrush(
                                strokePaint,
                                barBrushRect(strokePaint, groupRect),
                                strokeColor
                            );
                        strokeBrush->SetOpacity(barOpacity);
                        context->DrawRoundedRectangle(
                            rect, strokeBrush.Get(), volumeDecorStrokeWidth
                        );
                    }
                    Microsoft::WRL::ComPtr<ID2D1Brush> fillBrush = paintBrush(
                        fillPaint, barBrushRect(fillPaint, groupRect), fillColor
                    );
                    fillBrush->SetOpacity(barOpacity);
                    context->FillRoundedRectangle(rect, fillBrush.Get());
                } else {
                    Microsoft::WRL::ComPtr<ID2D1Brush> fill =
                        overlay ? overlayFill : normalFill;
                    Microsoft::WRL::ComPtr<ID2D1Brush> stroke =
                        overlay ? overlayStroke : normalStroke;
                    fill->SetOpacity(barOpacity);
                    stroke->SetOpacity(barOpacity);
                    const RgbaColor &strokeColor = overlay
                        ? style.volumeOverlayStroke
                        : style.volumeStroke;
                    const float volumeStrokeWidth = style.volumeEnabled
                        ? style.volumeStrokeWidth
                        : style.litStrokeWidth;
                    context->FillRoundedRectangle(rect, fill.Get());
                    if (volumeStrokeWidth > 0.0f && strokeColor.alpha > 0) {
                        context->DrawRoundedRectangle(
                            rect, stroke.Get(), volumeStrokeWidth
                        );
                    }
                }
                if (transformed) {
                    context->SetTransform(withViewport(base));
                }
            };
            for (int index = signalState.activeIndex + 1;
                 index < signalGeometry.count;
                 ++index) {
                drawColumn(index, false);
            }
            for (int index = 0; index <= signalState.activeIndex; ++index) {
                drawColumn(index, true);
            }
        }
        volumeFlashLayer.pop();
        if (shapeState.visible
            && shapeState.activeIndex >= 0
            && style.litOpacity > 0.0f
            && !litAutoDecorated) {
            context->SetTransform(withViewport(D2D1::Matrix3x2F::Translation(shapeDx, dy)));
            auto shapeBrush = [&](const RgbaColor &color, float opacity) {
                PaintStyle paint;
                paint.mode = "solid";
                paint.color = color;
                Microsoft::WRL::ComPtr<ID2D1Brush> brush = paintBrush(
                    paint, line->fillBounds, color
                );
                brush->SetOpacity(std::clamp(opacity, 0.0f, 1.0f));
                return brush;
            };
            auto drawRawShape = [&](const D2D1_RECT_F &rect,
                                    const RgbaColor &fillColor,
                                    const RgbaColor &strokeColor,
                                    float strokeWidth,
                                    float opacity) {
                auto fill = shapeBrush(fillColor, opacity);
                auto stroke = shapeBrush(strokeColor, opacity);
                if (style.litStyle == "star" || style.litStyle == "note8"
                    || style.litStyle == "note16"
                    || style.litStyle == "notepair") {
                    // 星型/音符：单位坐标路径几何（并集轮廓）平移到灯位。
                    fillLitDecorShape(rect, fill.Get());
                    if (strokeWidth > 0.0f && strokeColor.alpha > 0) {
                        strokeLitDecorShape(rect, stroke.Get(), strokeWidth);
                    }
                    return;
                }
                if (style.litStyle == "square") {
                    context->FillRectangle(rect, fill.Get());
                    if (strokeWidth > 0.0f && strokeColor.alpha > 0) {
                        context->DrawRectangle(rect, stroke.Get(), strokeWidth);
                    }
                } else if (style.litStyle == "rounded") {
                    const float radius = std::max(
                        (rect.right - rect.left) * 0.22f, 1.0f
                    );
                    const D2D1_ROUNDED_RECT rounded = D2D1::RoundedRect(
                        rect, radius, radius
                    );
                    context->FillRoundedRectangle(rounded, fill.Get());
                    if (strokeWidth > 0.0f && strokeColor.alpha > 0) {
                        context->DrawRoundedRectangle(
                            rounded, stroke.Get(), strokeWidth
                        );
                    }
                } else {
                    const D2D1_ELLIPSE ellipse = D2D1::Ellipse(
                        D2D1::Point2F(
                            (rect.left + rect.right) * 0.5f,
                            (rect.top + rect.bottom) * 0.5f
                        ),
                        (rect.right - rect.left) * 0.5f,
                        (rect.bottom - rect.top) * 0.5f
                    );
                    context->FillEllipse(ellipse, fill.Get());
                    if (strokeWidth > 0.0f && strokeColor.alpha > 0) {
                        context->DrawEllipse(ellipse, stroke.Get(), strokeWidth);
                    }
                }
            };
            // 形状灯「图片」模式：共用填充图缓存池（path+mtime+size 键控）。
            const bool litImageMode = style.litStyle == "image";
            ID2D1Bitmap1 *litImageBitmap = nullptr;
            if (litImageMode) {
                const auto imageFound = std::find_if(
                    impl_->images.begin(), impl_->images.end(),
                    [&](const Impl::CachedImage &image) {
                        return image.path == style.litImagePath
                            && image.modifiedMs == style.litImageModifiedMs
                            && image.size == style.litImageSize;
                    }
                );
                if (imageFound != impl_->images.end()) {
                    litImageBitmap = imageFound->bitmap.Get();
                }
            }
            for (int index = 0; index <= shapeState.activeIndex; ++index) {
                const bool active = index == shapeState.activeIndex;
                const auto entryRect = litLampRectAt(index);
                const auto entryState = lampEntryAt(index,
                    (entryRect.left + entryRect.right) * 0.5f,
                    (entryRect.top + entryRect.bottom) * 0.5f);
                const auto shapeBase = D2D1::Matrix3x2F::Translation(shapeDx, dy);
                context->SetTransform(withViewport(entryState.matrix * shapeBase));
                drawTransitionHalo(entryState, line->entryAnimation == "glow_in",
                    style.litOpacity * lineAnimationOpacity * (active ? shapeState.activeOpacity : 1.0f),
                    [&](ID2D1Brush *brush) { fillLitDecorShape(entryRect, brush); },
                    [&](ID2D1Brush *brush, float width) { strokeLitDecorShape(entryRect, brush, width); });
                if (entryState.opacity <= 0.0f) {
                    context->SetTransform(withViewport(shapeBase));
                    continue;
                }
                // 正在熄灭的灯整灯（阴影+柔化+灯体+高光）先进不透明图层、
                // 出层一次乘 alpha：高光/阴影是半透明层，逐笔刷各自乘会让
                // 灯体在渐入渐出中段提前透出背景（镜像 Painter 的整灯离屏
                // 合成；图层创建失败回退逐笔刷乘法）。
                const float lampAlpha = (active ? shapeState.activeOpacity : 1.0f)
                    * entryState.opacity;
                OpacityLayerScope lampFadeLayer;
                const bool lampFadeLayerActive = lampAlpha < 1.0f
                    && lampFadeLayer.prepare(context, lampAlpha);
                // lineAnimationOpacity 在逐笔刷兜底路径里承载行入退场动画
                // 透明度（图层可用时为 1），与音量柱 signalBrush 同口径。
                const float itemOpacity = style.litOpacity
                    * (lampFadeLayerActive ? 1.0f : lampAlpha)
                    * lineAnimationOpacity;
                if (lampFadeLayerActive) {
                    lampFadeLayer.push();
                }
                const float itemX = style.litOffsetX
                    + static_cast<float>(index)
                        * (shapeGeometry.size * 1.5f + shapeGeometry.tracking)
                    + (active ? shapeState.dx : 0.0f);
                const float itemY = shapeGroupY + (active ? shapeState.dy : 0.0f);
                const D2D1_RECT_F rect = D2D1::RectF(
                    itemX,
                    itemY,
                    itemX + shapeGeometry.size,
                    itemY + shapeGeometry.size
                );
                if (litImageMode && litImageBitmap != nullptr
                    && litImageBitmap->GetSize().width > 0.0f
                    && litImageBitmap->GetSize().height > 0.0f) {
                    // 图片 contain 进 size 方形槽位（Painter _draw_lit_image
                    // 同口径）；描边/柔化/阴影/高光为矢量形状专属。
                    const D2D1_SIZE_F dim = litImageBitmap->GetSize();
                    const float fit = std::min(
                        (rect.right - rect.left) / dim.width,
                        (rect.bottom - rect.top) / dim.height
                    );
                    const float drawW = dim.width * fit;
                    const float drawH = dim.height * fit;
                    const float centerX = (rect.left + rect.right) * 0.5f;
                    const float centerY = (rect.top + rect.bottom) * 0.5f;
                    context->DrawBitmap(
                        litImageBitmap,
                        D2D1::RectF(
                            centerX - drawW * 0.5f,
                            centerY - drawH * 0.5f,
                            centerX + drawW * 0.5f,
                            centerY + drawH * 0.5f
                        ),
                        std::clamp(itemOpacity, 0.0f, 1.0f)
                    );
                } else if (litImageMode) {
                    // 缺图/解码失败回退圆形（drawRawShape 的 ellipse 分支）。
                    drawRawShape(
                        rect,
                        style.litFill,
                        style.litStroke,
                        style.litStrokeWidth,
                        itemOpacity
                    );
                } else {
                    if (style.litShadow) {
                        const float shadowOffset = std::max(
                            shapeGeometry.size * 0.08f, 1.0f
                        );
                        drawRawShape(
                            D2D1::RectF(
                                rect.left + shadowOffset,
                                rect.top + shadowOffset,
                                rect.right + shadowOffset,
                                rect.bottom + shadowOffset
                            ),
                            RgbaColor{0, 0, 0, 89},
                            RgbaColor{0, 0, 0, 0},
                            0.0f,
                            itemOpacity
                        );
                    }
                    if (style.litStrokeSoften > 0.0f
                        && style.litStrokeWidth > 0.0f) {
                        RgbaColor softStroke = style.litStroke;
                        softStroke.alpha = 71;
                        drawRawShape(
                            rect,
                            style.litFill,
                            softStroke,
                            style.litStrokeWidth + style.litStrokeSoften,
                            itemOpacity
                        );
                    }
                    drawRawShape(
                        rect,
                        style.litFill,
                        style.litStroke,
                        style.litStrokeWidth,
                        itemOpacity
                    );
                    // 高光（原「边缘亮度」）常驻所有未熄灯并随灯淡出：仅画
                    // 在激活灯上会在其开始熄灭的瞬间无淡入地弹出一颗灰色
                    // 圆形（2026-10 修复，Painter 同口径）。
                    if (style.litEdgeBrightness > 0.0f) {
                        auto brush = shapeBrush(
                            RgbaColor{255, 255, 255, 255},
                            itemOpacity * std::min(
                                style.litEdgeBrightness * 0.55f, 1.0f
                            )
                        );
                        context->FillEllipse(
                            litHighlightEllipse(rect), brush.Get()
                        );
                    }
                }
                lampFadeLayer.pop();
                context->SetTransform(withViewport(shapeBase));
            }
        }
        // The layer must close before EndDraw; a Direct2D layer cannot outlive
        // the draw it was pushed in.
        lineOpacityLayer.pop();
        // auto 档装饰形状灯：画在行级不透明图层之外、变换只保留入场动画
        // 分量（入场与正文同步、退场不跟随——独立悬浮模块靠自身倒计时
        // 转场淡出；镜像 Painter 的 entry-only 取值与 _draw_lit_decorated_group
        // 的逐灯「发光+本体」单元/整组合成语义）。
        if (litAutoDecorated
            && shapeState.visible
            && shapeState.activeIndex >= 0
            && style.litOpacity > 0.0f) {
            const LineAnimationState litEntry = lineEntryAnimationAt(*line);
            const float litAutoDx = shapeDx - animation.dx + litEntry.dx;
            const float litAutoDy = dy - animation.dy + litEntry.dy;
            const D2D1_MATRIX_3X2_F litBase =
                D2D1::Matrix3x2F::Translation(litAutoDx, litAutoDy);
            const D2D1_RECT_F litGroupRect = litLampGroupRect();
            // 组级透明度（litOpacity × 行入场透明度）整组一次乘回：发光多
            // pass 与灯体必须作为整体明灭（镜像 Painter 整组离屏合成；图层
            // 失败回退逐笔刷）。
            const float litGroupAlpha = std::clamp(
                style.litOpacity * litEntry.opacity, 0.0f, 1.0f
            );
            OpacityLayerScope litGroupLayer;
            const bool litGroupLayerActive = litGroupAlpha < 1.0f
                && litGroupLayer.prepare(context, litGroupAlpha);
            const float litBrushAlpha = litGroupLayerActive
                ? 1.0f
                : litGroupAlpha;
            if (litGroupLayerActive) {
                litGroupLayer.push();
            }
            context->SetTransform(withViewport(litBase));
            // 图片模式位图（与 custom 路径同缓存口径）；缺图回退装饰圆形。
            ID2D1Bitmap1 *litAutoImageBitmap = nullptr;
            if (style.litStyle == "image") {
                const auto imageFound = std::find_if(
                    impl_->images.begin(), impl_->images.end(),
                    [&](const Impl::CachedImage &image) {
                        return image.path == style.litImagePath
                            && image.modifiedMs == style.litImageModifiedMs
                            && image.size == style.litImageSize;
                    }
                );
                if (imageFound != impl_->images.end()) {
                    litAutoImageBitmap = imageFound->bitmap.Get();
                }
            }
            const int lampElapsed = std::max(
                tMs - (signalEndMs - signalActiveDuration), 0
            );
            auto litGlowLayerAt = [&](int index) -> VolumeBarGlowLayer * {
                for (VolumeBarGlowLayer &layer : litGlowLayers) {
                    if (layer.barIndex == index) {
                        return &layer;
                    }
                }
                return nullptr;
            };
            for (int index = 0; index <= shapeState.activeIndex; ++index) {
                const bool active = index == shapeState.activeIndex;
                const D2D1_RECT_F rect = litLampRectAt(index);
                const float centerX = (rect.left + rect.right) * 0.5f;
                const float centerY = (rect.top + rect.bottom) * 0.5f;
                const auto entryState = lampEntryAt(index, centerX, centerY);
                context->SetTransform(withViewport(entryState.matrix * litBase));
                drawTransitionHalo(entryState, line->entryAnimation == "glow_in",
                    litBrushAlpha * (active ? shapeState.activeOpacity : 1.0f),
                    [&](ID2D1Brush *brush) { fillLitDecorShape(rect, brush); },
                    [&](ID2D1Brush *brush, float width) { strokeLitDecorShape(rect, brush, width); });
                if (entryState.opacity <= 0.0f) {
                    context->SetTransform(withViewport(litBase));
                    continue;
                }
                // 正在熄灭的灯整灯（发光+描边+填充+高光）先进不透明图层、
                // 出层一次乘转场 alpha（镜像 Painter 的逐灯缓冲）。
                const float lampAlpha = (active ? shapeState.activeOpacity : 1.0f)
                    * entryState.opacity;
                OpacityLayerScope lampFadeLayer;
                const bool lampFadeLayerActive = lampAlpha < 1.0f
                    && lampFadeLayer.prepare(context, lampAlpha);
                const float itemOpacity = litBrushAlpha
                    * (lampFadeLayerActive ? 1.0f : lampAlpha);
                if (lampFadeLayerActive) {
                    lampFadeLayer.push();
                }
                float pulse = 1.0f;
                if (litZoomPulse && signalActiveDuration > 0) {
                    const int lampStart = signalActiveDuration
                        * (shapeGeometry.count - index - 1)
                        / shapeGeometry.count;
                    const int lampEnd = signalActiveDuration
                        * (shapeGeometry.count - index)
                        / shapeGeometry.count;
                    pulse = zoomPulseScale(
                        lampElapsed,
                        lampStart,
                        lampEnd,
                        style.zoomPulseCurveLevel,
                        style.zoomPulsePeakPct
                    );
                }
                const D2D1_MATRIX_3X2_F lampMatrix =
                    pulse != 1.0f
                        ? barCenteredMatrix(
                              0.0f,
                              0.0f,
                              0.0f,
                              pulse,
                              pulse,
                              0.0f,
                              centerX,
                              centerY
                          )
                        : D2D1::Matrix3x2F::Identity();
                context->SetTransform(withViewport(lampMatrix * entryState.matrix * litBase));
                // 发光（blur-then-transform；源恒满强度，透明度由图层承载）。
                if (VolumeBarGlowLayer *glowLayer = litGlowLayerAt(index)) {
                    for (int sigma : glowLayer->sigmas) {
                        checkHr(
                            glowLayer->blur->SetValue(
                                D2D1_GAUSSIANBLUR_PROP_STANDARD_DEVIATION,
                                static_cast<float>(sigma)
                            ),
                            "ID2D1Effect::SetValue(lit glow sigma)",
                            device_
                        );
                        context->DrawImage(
                            glowLayer->blur,
                            D2D1::Point2F(
                                glowLayer->layerRect.left,
                                glowLayer->layerRect.top
                            ),
                            D2D1::RectF(
                                0.0f,
                                0.0f,
                                glowLayer->layerRect.right
                                    - glowLayer->layerRect.left,
                                glowLayer->layerRect.bottom
                                    - glowLayer->layerRect.top
                            )
                        );
                    }
                }
                if (litAutoImageBitmap != nullptr
                    && litAutoImageBitmap->GetSize().width > 0.0f
                    && litAutoImageBitmap->GetSize().height > 0.0f) {
                    const D2D1_SIZE_F dim = litAutoImageBitmap->GetSize();
                    const float fit = std::min(
                        (rect.right - rect.left) / dim.width,
                        (rect.bottom - rect.top) / dim.height
                    );
                    const float drawW = dim.width * fit;
                    const float drawH = dim.height * fit;
                    context->DrawBitmap(
                        litAutoImageBitmap,
                        D2D1::RectF(
                            centerX - drawW * 0.5f,
                            centerY - drawH * 0.5f,
                            centerX + drawW * 0.5f,
                            centerY + drawH * 0.5f
                        ),
                        std::clamp(itemOpacity, 0.0f, 1.0f)
                    );
                } else {
                    // 阴影装饰：偏移整影（外圈描边宽 + 填充），镜像柱体
                    // drawColumn 的 shadow 分支与 drawShadowSilhouette。
                    if (litDecor.decorationKindForState(true) == "shadow"
                        && (litDecor.shadowOffsetXForState(true) != 0.0f
                            || litDecor.shadowOffsetYForState(true) != 0.0f)) {
                        const float shadowDx
                            = litDecor.shadowOffsetXForState(true)
                                * litDecorScale;
                        const float shadowDy
                            = litDecor.shadowOffsetYForState(true)
                                * litDecorScale;
                        if (shadowDx != 0.0f || shadowDy != 0.0f) {
                            const float shadowOuter
                                = litDecorStroke2Width > 0.0f
                                    ? litDecorStrokeWidth
                                        + litDecorStroke2Width
                                    : litDecorStrokeWidth;
                            Microsoft::WRL::ComPtr<ID2D1Brush> decorBrush
                                = paintBrush(
                                    litDecor.afterDecorPaint,
                                    litGroupRect,
                                    litDecor.afterDecor
                                );
                            decorBrush->SetOpacity(itemOpacity);
                            const D2D1_RECT_F shadowRect = D2D1::RectF(
                                rect.left + shadowDx,
                                rect.top + shadowDy,
                                rect.right + shadowDx,
                                rect.bottom + shadowDy
                            );
                            if (shadowOuter > 0.0f) {
                                strokeLitDecorShape(
                                    shadowRect, decorBrush.Get(), shadowOuter
                                );
                            }
                            fillLitDecorShape(shadowRect, decorBrush.Get());
                        }
                    }
                    if (litDecorStroke2Width > 0.0f
                        && litDecor.afterStroke2.alpha > 0) {
                        Microsoft::WRL::ComPtr<ID2D1Brush> stroke2Brush
                            = paintBrush(
                                litDecor.afterStroke2Paint,
                                litGroupRect,
                                litDecor.afterStroke2
                            );
                        stroke2Brush->SetOpacity(itemOpacity);
                        strokeLitDecorShape(
                            rect,
                            stroke2Brush.Get(),
                            litDecorStrokeWidth + litDecorStroke2Width
                        );
                    }
                    if (litDecorStrokeWidth > 0.0f
                        && litDecor.afterStroke.alpha > 0) {
                        Microsoft::WRL::ComPtr<ID2D1Brush> strokeBrush
                            = paintBrush(
                                litDecor.afterStrokePaint,
                                litGroupRect,
                                litDecor.afterStroke
                            );
                        strokeBrush->SetOpacity(itemOpacity);
                        strokeLitDecorShape(
                            rect, strokeBrush.Get(), litDecorStrokeWidth
                        );
                    }
                    Microsoft::WRL::ComPtr<ID2D1Brush> fillBrush = paintBrush(
                        litDecor.afterFillPaint, litGroupRect, litDecor.afterFill
                    );
                    fillBrush->SetOpacity(itemOpacity);
                    fillLitDecorShape(rect, fillBrush.Get());
                    // 高光常驻所有未熄灯，画在装饰栈之上（Painter 同口径）。
                    if (style.litEdgeBrightness > 0.0f) {
                        const D2D1_ELLIPSE highlight = litHighlightEllipse(rect);
                        PaintStyle highlightPaint;
                        highlightPaint.mode = "solid";
                        highlightPaint.color = RgbaColor{255, 255, 255, 255};
                        Microsoft::WRL::ComPtr<ID2D1Brush> highlightBrush
                            = paintBrush(
                                highlightPaint,
                                litGroupRect,
                                RgbaColor{255, 255, 255, 255}
                            );
                        highlightBrush->SetOpacity(
                            itemOpacity * std::min(
                                style.litEdgeBrightness * 0.55f, 1.0f
                            )
                        );
                        context->FillEllipse(highlight, highlightBrush.Get());
                    }
                }
                lampFadeLayer.pop();
            }
            litGroupLayer.pop();
        }
        endDrawMeasured(
            "ID2D1DeviceContext::EndDraw(frame layers)",
            frameDiagnostics.endDrawFrameLayersMs,
            frameDiagnostics.endDrawFrameLayersCount
        );
        if (noiseSource) {
            context->SetTarget(targetBitmap);
            context->SetTransform(D2D1::Matrix3x2F::Identity());
            context->BeginDraw();
            const float cell = static_cast<float>(std::max(1, static_cast<int>(scene.height / 1080.0f + 0.5f)));
            const auto rect = D2D1::RectF(0, 0, static_cast<float>(scene.width), static_cast<float>(scene.height));
            const auto composite = [&](ID2D1Bitmap1 *mask, float opacity, float offset) {
                const auto brush = createNoiseMaskBrush(context, mask, cell, device_);
                context->PushLayer(D2D1::LayerParameters(rect, nullptr,
                    D2D1_ANTIALIAS_MODE_ALIASED, D2D1::IdentityMatrix(), opacity, brush.Get()), nullptr);
                count(frameDiagnostics.layerPush);
                context->DrawBitmap(noiseSource, D2D1::RectF(0, offset, rect.right, rect.bottom + offset),
                    1.0f, D2D1_BITMAP_INTERPOLATION_MODE_NEAREST_NEIGHBOR, rect);
                context->PopLayer();
            };
            const float coverage = noiseCoverage / 64.0f;
            const float envelope = 4 * coverage * (1 - coverage);
            constexpr float distances[] = {0.05f, 0.10f, 0.16f, 0.23f};
            constexpr float alphas[] = {0.50f, 0.30f, 0.18f, 0.10f};
            for (int index = 0; index < 4; ++index) {
                const float offset = std::floor(style.fontSize * distances[index] + 0.5f);
                composite(noiseMask(0, true), envelope * alphas[index], offset);
            }
            composite(noiseMask(noiseCoverage, false), 1.0f, 0.0f);
            checkHr(context->EndDraw(), "EndDraw(noise composite)", device_);
        }
        renderedAnyLine = true;
        for (MainGlowLayer &layer : mainGlowLayers) {
            layer.blur->SetInput(0, nullptr);
        }
        for (RubyGlowLayer &layer : rubyGlowLayers) {
            layer.blur->SetInput(0, nullptr);
        }
        for (InlineGlowLayer &layer : inlineGlowLayers) {
            if (layer.blur != nullptr) {
                layer.blur->SetInput(0, nullptr);
            }
        }
        // This line's composite is flushed; scratches can serve the next line.
        // Bursts (e.g. whole-line utopia outros) may allocate past the cap;
        // those extra entries are released here so steady state keeps at most
        // the cap's worth of scene-sized scratch memory resident.
        constexpr std::size_t kGlowPoolCap = 8;
        impl_->glowScratchInUse = 0;
        impl_->glowEffectInUse = 0;
        if (impl_->glowScratchPool.size() > kGlowPoolCap) {
            impl_->glowScratchPool.resize(kGlowPoolCap);
        }
        if (impl_->glowEffectPool.size() > kGlowPoolCap) {
            impl_->glowEffectPool.resize(kGlowPoolCap);
        }
        // Bitmap-guide decor effects bind fresh inputs on every draw, so
        // rewinding the counters is enough to reuse them on the next line.
        impl_->decorTintEffectInUse = 0;
        impl_->decorBlurEffectInUse = 0;
        impl_->decorCompositeEffectInUse = 0;
        if (impl_->decorTintEffectPool.size() > kGlowPoolCap) {
            impl_->decorTintEffectPool.resize(kGlowPoolCap);
        }
        if (impl_->decorBlurEffectPool.size() > kGlowPoolCap) {
            impl_->decorBlurEffectPool.resize(kGlowPoolCap);
        }
        if (impl_->decorCompositeEffectPool.size() > kGlowPoolCap) {
            impl_->decorCompositeEffectPool.resize(kGlowPoolCap);
        }
      }
    }

    if (!renderedAnyLine && !frameCleared) {
        context->SetTarget(targetBitmap);
        context->SetTransform(D2D1::Matrix3x2F::Identity());
        context->BeginDraw();
        context->Clear(D2D1::ColorF(0.0f, 0.0f));
        endDrawMeasured(
            "ID2D1DeviceContext::EndDraw(empty frame)",
            frameDiagnostics.endDrawEmptyFrameMs,
            frameDiagnostics.endDrawEmptyFrameCount
        );
    }

    context->SetTarget(nullptr);
    context->SetTransform(D2D1::Matrix3x2F::Identity());
    const double renderMs = elapsedMs(renderStart);
    nativeTrace("frame %d phase draws done render=%.1fms", tMs, renderMs);
    // 自适应预热调度的反馈信号（α=0.2 EMA + 当前项目时间判可见行）：
    // 预热线程按「帧预算−EMA」的富余度决定何时/何序创建 realization。
    impl_->lastRenderedTimeMs.store(tMs, std::memory_order_release);
    const float previousEma = impl_->frameRenderMsEma.load(
        std::memory_order_relaxed
    );
    impl_->frameRenderMsEma.store(
        previousEma <= 0.0f
            ? static_cast<float>(renderMs)
            : previousEma * 0.8f + static_cast<float>(renderMs) * 0.2f,
        std::memory_order_release
    );

    if (!readback) {
        ProbeResult result;
        result.renderMs = renderMs;
        result.surface.width = scene.width;
        result.surface.height = scene.height;
        result.surface.stride = scene.width * 4;
        result.surface.pixelFormat = PixelFormat::Bgra8888Premultiplied;
        finalizeDiagnostics(result);
        return result;
    }

    const auto readbackStart = Clock::now();
    ID3D11Texture2D *stagingTexture = impl_->frameStagingTexture.Get();
    const int fixedCropTop = std::clamp(
        scene.exportCropTop, 0, std::max(scene.height - 1, 0)
    );
    const int fixedCropHeight = std::clamp(
        scene.exportCropHeight,
        0,
        std::max(scene.height - fixedCropTop, 0)
    );
    const bool fixedCrop = !compactBands
        && fixedCropHeight > 0
        && (fixedCropTop > 0 || fixedCropHeight < scene.height);
    std::vector<std::pair<int, int>> fixedBands;
    int fixedBandsHeight = 0;
    if (!compactBands) {
        fixedBands.reserve(scene.exportBands.size());
        for (const auto &[rawTop, rawHeight] : scene.exportBands) {
            const int top = std::clamp(rawTop, 0, std::max(scene.height - 1, 0));
            const int height = std::clamp(
                rawHeight, 0, std::max(scene.height - top, 0)
            );
            if (height > 0) {
                fixedBands.emplace_back(top, height);
                fixedBandsHeight += height;
            }
        }
    }
    std::vector<std::pair<int, int>> mergedIntervals;
    if (compactBands) {
        std::sort(readbackIntervals.begin(), readbackIntervals.end());
        for (const auto &interval : readbackIntervals) {
            if (mergedIntervals.empty()
                || interval.first > mergedIntervals.back().second + 2) {
                mergedIntervals.push_back(interval);
            } else {
                mergedIntervals.back().second = std::max(
                    mergedIntervals.back().second, interval.second
                );
            }
        }
    }
    if (compactBands && mergedIntervals.empty()) {
        ProbeResult result;
        result.renderMs = renderMs;
        result.readbackMs = elapsedMs(readbackStart);
        result.surface.width = scene.width;
        result.surface.height = scene.height;
        result.surface.stride = scene.width * 4;
        result.surface.pixelFormat = PixelFormat::Bgra8888Premultiplied;
        finalizeDiagnostics(result);
        return result;
    }
    // 回读整段（staging 拷贝 + event query + Map + Unmap）独占 immediate
    // context：多 worker 并发回读是 D3D11 未定义行为，实测可在驱动内
    // 永久死锁（2026-10 拖大后 G5 播放楔死根因，重启新进程也必现）。
    // 典型 Map ≤1ms，锁竞争对吞吐影响有限；G2D 渲染本身不受影响。
    nativeTrace("frame %d phase readback-lock wait", tMs);
    const std::lock_guard<std::mutex> immediateContextLock(
        device_.immediateContextMutex()
    );
    nativeTrace("frame %d phase readback-lock held", tMs);
    if (compactBands) {
        int packedTop = 0;
        for (const auto &[top, bottom] : mergedIntervals) {
            D3D11_BOX sourceBox{};
            sourceBox.left = 0;
            sourceBox.right = static_cast<UINT>(scene.width);
            sourceBox.top = static_cast<UINT>(top);
            sourceBox.bottom = static_cast<UINT>(bottom);
            sourceBox.front = 0;
            sourceBox.back = 1;
            device_.d3dContext()->CopySubresourceRegion(
                stagingTexture,
                0,
                0,
                static_cast<UINT>(packedTop),
                0,
                targetTexture,
                0,
                &sourceBox
            );
            packedTop += bottom - top;
        }
    } else if (!fixedBands.empty()) {
        int packedTop = 0;
        for (const auto &[top, height] : fixedBands) {
            D3D11_BOX sourceBox{};
            sourceBox.left = 0;
            sourceBox.right = static_cast<UINT>(scene.width);
            sourceBox.top = static_cast<UINT>(top);
            sourceBox.bottom = static_cast<UINT>(top + height);
            sourceBox.front = 0;
            sourceBox.back = 1;
            device_.d3dContext()->CopySubresourceRegion(
                stagingTexture,
                0,
                0,
                static_cast<UINT>(packedTop),
                0,
                targetTexture,
                0,
                &sourceBox
            );
            packedTop += height;
        }
    } else if (fixedCrop) {
        D3D11_BOX sourceBox{};
        sourceBox.left = 0;
        sourceBox.right = static_cast<UINT>(scene.width);
        sourceBox.top = static_cast<UINT>(fixedCropTop);
        sourceBox.bottom = static_cast<UINT>(fixedCropTop + fixedCropHeight);
        sourceBox.front = 0;
        sourceBox.back = 1;
        device_.d3dContext()->CopySubresourceRegion(
            stagingTexture,
            0,
            0,
            0,
            0,
            targetTexture,
            0,
            &sourceBox
        );
    } else {
        device_.d3dContext()->CopyResource(stagingTexture, targetTexture);
    }
    D3D11_MAPPED_SUBRESOURCE mapped{};
    const auto gpuWaitStart = Clock::now();
    nativeTrace("frame %d phase staging copied, gpu-wait begin", tMs);
    // 有界回读等待：Map(staging, READ, 0) 会阻塞到 GPU 完成，设备级停顿
    // （多 worker 各自持有独立 D3D 设备时的驱动级 wedge）会让它无限挂死整
    // 个 worker 线程，宿主只看到 2s 协议超时然后整进程重启（2026-10 预览
    // 卡死循环的根因）。先发 event query 轮询完成度，超过截止时间抛错，
    // 让该帧以错误响应返回、worker 线程保持可用。
    {
        // 截止时间自适应：本帧绘制耗时 × 20 倍余量，夹在 [1.5s, 2.0s]。
        // 慢机器上单帧绘制本身就要几百 ms 时，固定 1.5s 会把合法回读误杀
        // （2026-10 用户拍板 20 倍）；上界 2.0s 对齐预览宿主的帧响应超时——
        // 超过它宿主本来就会放弃这一帧，无需 sidecar 更宽容。
        static constexpr double kReadbackMargin = 20.0;
        static constexpr int kReadbackWaitMinMs = 1500;
        static constexpr int kReadbackWaitMaxMs = 2000;
        const int readbackWaitTimeoutMs = std::clamp(
            static_cast<int>(renderMs * kReadbackMargin),
            kReadbackWaitMinMs,
            kReadbackWaitMaxMs
        );
        D3D11_QUERY_DESC queryDesc{};
        queryDesc.Query = D3D11_QUERY_EVENT;
        Microsoft::WRL::ComPtr<ID3D11Query> readbackQuery;
        checkHr(
            device_.d3dDevice()->CreateQuery(
                &queryDesc,
                readbackQuery.ReleaseAndGetAddressOf()
            ),
            "ID3D11Device::CreateQuery(frame readback event)",
            device_
        );
        device_.d3dContext()->End(readbackQuery.Get());
        bool gpuDone = false;
        const auto spinDeadline =
            gpuWaitStart + std::chrono::milliseconds(2);
        const auto waitDeadline =
            gpuWaitStart + std::chrono::milliseconds(readbackWaitTimeoutMs);
        HRESULT getDataHr = S_FALSE;
        while (true) {
            getDataHr =
                device_.d3dContext()->GetData(readbackQuery.Get(), nullptr, 0, 0);
            if (getDataHr != S_FALSE) {
                gpuDone = getDataHr == S_OK;
                break;
            }
            const auto now = Clock::now();
            // 正常回读（≤1ms）用自旋等待即可，Sleep(1) 的定时器粒度会给每帧
            // 平添 1-15ms；只有等过自旋窗口仍未完成时才退化为毫秒级休眠，
            // 直到截止时间（设备 wedge 场景）。
            if (now < spinDeadline) {
                YieldProcessor();
                continue;
            }
            if (now >= waitDeadline) {
                break;
            }
            Sleep(1);
        }
        if (!gpuDone) {
            if (FAILED(getDataHr)) {
                checkHr(getDataHr, "ID3D11DeviceContext::GetData(frame readback)", device_);
            }
            throw std::runtime_error(
                "frame readback timeout: GPU did not finish within "
                + std::to_string(readbackWaitTimeoutMs) + "ms"
            );
        }
    }
    nativeTrace("frame %d phase map begin", tMs);
    checkHr(
        device_.d3dContext()->Map(stagingTexture, 0, D3D11_MAP_READ, 0, &mapped),
        "ID3D11DeviceContext::Map(frame)",
        device_
    );
    nativeTrace("frame %d phase map done", tMs);
    frameDiagnostics.gpuWaitMs = elapsedMs(gpuWaitStart);

    ProbeResult result;
    result.renderMs = renderMs;
    result.surface.width = scene.width;
    result.surface.height = !fixedBands.empty()
        ? fixedBandsHeight
        : (fixedCrop ? fixedCropHeight : scene.height);
    result.surface.stride = scene.width * 4;
    result.surface.pixelFormat = PixelFormat::Bgra8888Premultiplied;
    int packedHeight = !fixedBands.empty()
        ? fixedBandsHeight
        : (fixedCrop ? fixedCropHeight : scene.height);
    if (compactBands) {
        packedHeight = 0;
        for (const auto &[top, bottom] : mergedIntervals) {
            result.surface.bands.push_back(RenderSurface::Band{
                top,
                bottom - top,
                packedHeight,
            });
            packedHeight += bottom - top;
        }
    }
    result.surface.bytes.resize(
        static_cast<std::size_t>(result.surface.stride) * packedHeight
    );
    const auto readbackCopyStart = Clock::now();
    for (int y = 0; y < packedHeight; ++y) {
        const auto *source = static_cast<const std::uint8_t *>(mapped.pData)
            + static_cast<std::size_t>(mapped.RowPitch) * y;
        auto *destination = result.surface.bytes.data()
            + static_cast<std::size_t>(result.surface.stride) * y;
        std::memcpy(destination, source, static_cast<std::size_t>(result.surface.stride));
    }
    frameDiagnostics.readbackCopyMs = elapsedMs(readbackCopyStart);
    device_.d3dContext()->Unmap(stagingTexture, 0);
    result.readbackMs = elapsedMs(readbackStart);
    finalizeDiagnostics(result);
    return result;
}

NativePreviewResult Direct2DGpuBackend::presentFrame(
    int tMs,
    const NativePreviewTarget &target,
    int generation
) {
    purgeForeignFrameGenerations(generation);
    const int slotIndex = acquireFrameStoreSlot(generation, tMs);
    const auto rendered = renderFrameInternal(tMs, false, false, slotIndex);
    registerFrameStoreSlot(
        slotIndex, generation, tMs,
        rendered.frameDiagnostics.realizationPathReady,
        rendered.frameDiagnostics.realizationGeneration
    );
    if (!rendered.frameDiagnostics.realizationPathReady && realizationPathReady()) {
        impl_->frameStore[static_cast<std::size_t>(slotIndex)].tMs = -1;
        NativePreviewResult result;
        result.dropped = true;
        result.realizationPathStale = true;
        return result;
    }
    // present 的 backbuffer 拷贝走 immediate context，与回读互斥。
    NativePreviewResult result;
    {
        const std::lock_guard<std::mutex> immediateContextLock(
            device_.immediateContextMutex()
        );
        result = previewSurface_.present(
            device_.d3dDevice(),
            device_.d3dContext(),
            impl_->frameStore[static_cast<std::size_t>(slotIndex)].texture.Get(),
            rendered.renderMs,
            target
        );
    }
    // 本帧的路径与资源版本：preview 返回值里没有，必须从渲染诊断补回，
    // 否则上屏侧永远看不到「这帧是谁画的」（2026-10 上屏探针实测
    // present 返回 false/0 而渲染是 true/1）。
    result.realizationPathReady =
        rendered.frameDiagnostics.realizationPathReady;
    result.realizationGeneration =
        rendered.frameDiagnostics.realizationGeneration;
    return result;
}

void Direct2DGpuBackend::closeNativePreview() {
    previewSurface_.close();
}

void Direct2DGpuBackend::pumpNativePreviewMessages() {
    previewSurface_.pumpMessages();
}

NativeRenderOnlyResult Direct2DGpuBackend::renderFrameOnly(
    int tMs,
    int generation
) {
    purgeForeignFrameGenerations(generation);
    const int slotIndex = acquireFrameStoreSlot(generation, tMs);
    const auto rendered = renderFrameInternal(tMs, false, false, slotIndex);
    registerFrameStoreSlot(
        slotIndex, generation, tMs,
        rendered.frameDiagnostics.realizationPathReady,
        rendered.frameDiagnostics.realizationGeneration
    );
    NativeRenderOnlyResult result;
    result.renderMs = rendered.renderMs;
    result.frameDiagnostics = rendered.frameDiagnostics;
    return result;
}

NativePreviewResult Direct2DGpuBackend::presentRendered(
    const NativePreviewTarget &target,
    int generation,
    int tMs
) {
    NativePreviewResult result;
    int found = -1;
    for (std::size_t index = 0; index < impl_->frameStore.size(); ++index) {
        const Impl::FrameStoreSlot &slot = impl_->frameStore[index];
        if (slot.tMs >= 0 && slot.generation == generation && slot.tMs == tMs) {
            found = static_cast<int>(index);
            break;
        }
    }
    if (found < 0) {
        // 帧仓未命中（代际已翻 / 槽被池满策略丢弃）：丢帧而非上错帧。
        result.dropped = true;
        return result;
    }
    purgeForeignFrameGenerations(generation);
    const std::size_t foundIndex = static_cast<std::size_t>(found);
    result.realizationPathReady =
        impl_->frameStore[foundIndex].realizationPathReady;
    result.realizationGeneration =
        impl_->frameStore[foundIndex].realizationGeneration;
    if (!impl_->frameStore[foundIndex].realizationPathReady && realizationPathReady()) {
        impl_->frameStore[foundIndex].tMs = -1;
        result.dropped = true;
        result.realizationPathStale = true;
        return result;
    }
    {
        // present 的 backbuffer 拷贝走 immediate context，与回读互斥。
        // previewSurface_.present 返回的是整份新结果：帧仓的路径/资源版本
        // 必须先取出，返回后补回（否则上屏诊断恢复默认值——2026-10 真实
        // 上屏探针：渲染 true/1，上屏 false/0）。
        const bool slotPathReady =
            impl_->frameStore[foundIndex].realizationPathReady;
        const std::uint64_t slotGeneration =
            impl_->frameStore[foundIndex].realizationGeneration;
        const std::lock_guard<std::mutex> immediateContextLock(
            device_.immediateContextMutex()
        );
        result = previewSurface_.present(
            device_.d3dDevice(),
            device_.d3dContext(),
            impl_->frameStore[foundIndex].texture.Get(),
            0.0,
            target
        );
        result.realizationPathReady = slotPathReady;
        result.realizationGeneration = slotGeneration;
    }
    // 时间丢弃：到点帧已上屏，同代里更早的帧永远不会再被播放，登记
    // 即刻释放（纹理保留复用，避免 seek 前后反复分配全幅目标）。
    for (Impl::FrameStoreSlot &slot : impl_->frameStore) {
        if (slot.tMs >= 0 && slot.generation == generation && slot.tMs < tMs) {
            slot.tMs = -1;
        }
    }
    return result;
}

int Direct2DGpuBackend::acquireFrameStoreSlot(
    int generation,
    std::int64_t tMs
) {
    if (impl_->frameStore.empty()) {
        impl_->frameStore.resize(impl_->frameStoreCapacity);
    }
    const std::uint64_t use = ++impl_->frameStoreUseSerial;
    std::size_t chosen = impl_->frameStore.size();
    // 同一帧重渲（暂停态重复请求同 t / EMA 抖动回落）：复用原槽覆盖。
    for (std::size_t index = 0; index < impl_->frameStore.size(); ++index) {
        if (impl_->frameStore[index].generation == generation
            && impl_->frameStore[index].tMs == tMs) {
            chosen = index;
            break;
        }
    }
    if (chosen == impl_->frameStore.size()) {
        // 空闲槽优先（未登记 = 从未渲染 / 已消费 / 已作废）。
        for (std::size_t index = 0; index < impl_->frameStore.size(); ++index) {
            if (impl_->frameStore[index].tMs < 0) {
                chosen = index;
                break;
            }
        }
    }
    if (chosen == impl_->frameStore.size()) {
        // 池满：丢最久未用的登记帧（时间策略的池满兜底；Python 侧调度
        // 队列容量已钳到仓容量，这里只在代际搅动余波里触达）。
        std::uint64_t oldest = impl_->frameStore[0].lastUse;
        chosen = 0;
        for (std::size_t index = 1; index < impl_->frameStore.size(); ++index) {
            if (impl_->frameStore[index].lastUse < oldest) {
                oldest = impl_->frameStore[index].lastUse;
                chosen = index;
            }
        }
    }
    Impl::FrameStoreSlot &slot = impl_->frameStore[chosen];
    // 认领即摘牌：渲染中途抛错时该槽必须以空闲收场，绝不能带着旧登记
    // （像素可能已被部分绘制污染）留在仓里被后续 present 取走。
    slot.generation = -1;
    slot.tMs = -1;
    slot.lastUse = use;
    return static_cast<int>(chosen);
}

void Direct2DGpuBackend::registerFrameStoreSlot(
    int index,
    int generation,
    std::int64_t tMs,
    bool pathReady,
    std::uint64_t realizationGeneration
) {
    Impl::FrameStoreSlot &slot = impl_->frameStore[
        static_cast<std::size_t>(index)
    ];
    slot.generation = generation;
    slot.realizationPathReady = pathReady;
    slot.realizationGeneration = realizationGeneration;
    slot.tMs = tMs;
    slot.lastUse = ++impl_->frameStoreUseSerial;
}

void Direct2DGpuBackend::clearFrameStoreRegistrations() {
    for (Impl::FrameStoreSlot &slot : impl_->frameStore) {
        slot.generation = -1;
        slot.tMs = -1;
    }
}

void Direct2DGpuBackend::releaseFrameStoreTextures() {
    impl_->frameStore.clear();
}

void Direct2DGpuBackend::purgeForeignFrameGenerations(int generation) {
    for (Impl::FrameStoreSlot &slot : impl_->frameStore) {
        if (slot.tMs >= 0 && slot.generation != generation) {
            // seek / 样式改动翻代际后，旧代整帧永不再播：连纹理一起释放，
            // 不让至多一仓的旧全幅纹理在弱显存机器上压秤。
            slot.texture.Reset();
            slot.bitmap.Reset();
            slot.generation = -1;
            slot.tMs = -1;
        }
    }
}

}  // namespace krok::subtitle::native
